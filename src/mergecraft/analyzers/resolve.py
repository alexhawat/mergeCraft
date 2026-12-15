"""Execution-mode resolution for catalog analyzers (D4, D5)."""

from __future__ import annotations

import shlex
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from mergecraft.analyzers.detect import (
    _eslint_command_prefix,
    has_gherkin_lint_config,
    has_markdownlint_config,
    has_phpstan_config,
    has_prisma_lint_config,
    has_sqlfluff_dialect,
    resolve_repo_tool,
)
from mergecraft.analyzers.trust import (
    IN_PROCESS_ANALYZER_IDS,
    IN_PROCESS_CONFIG_NOTE,
    IN_PROCESS_VERSION_NOTES,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from mergecraft.analyzers.manifest import AnalyzerManifest, TrustTier

_CATALOG_DIR = Path(__file__).resolve().parent / "catalog"
_CATALOG_PREFIX = "@catalog:"
FILES_TOKEN = "{files}"
TRUFFLEHOG_CONFIG_TOKEN = "{trufflehog_config}"

ExecutionMode = Literal["repo-native", "ci-result", "managed", "container", "skip"]

_TYPE_CHECKER_IDS = frozenset({"mypy", "pyright", "basedpyright"})


@dataclass(frozen=True, slots=True)
class AnalyzerPlan:
    """Resolved execution plan for one analyzer."""

    manifest_id: str
    mode: ExecutionMode
    argv: tuple[str, ...] = ()
    cwd: Path | None = None
    env: dict[str, str] = field(default_factory=dict)
    timeout_s: int = 300
    version_note: str | None = None
    config_note: str | None = None
    reason: str | None = None


def _repo_tool_binary(manifest: AnalyzerManifest) -> str:
    return manifest.command[0]


def _format_version_note(
    manifest: AnalyzerManifest,
    *,
    repo_tool_version: str | None,
    config_note: str | None,
) -> str | None:
    if not repo_tool_version:
        return None
    parts = [f"ran repo-native {manifest.id} ({repo_tool_version})"]
    if config_note:
        parts.append(f"config: {config_note}")
    return "; ".join(parts)


def detect_repo_tool(
    manifest: AnalyzerManifest, repo_root: Path
) -> tuple[bool, str | None, str | None]:
    """Reuse prep-style PATH detection for repo-native execution (D4)."""
    resolution, skip_reason = resolve_repo_tool(
        manifest.id,
        repo_root=repo_root,
        command_binary=_repo_tool_binary(manifest),
    )
    if resolution is None:
        return False, None, None
    _ = skip_reason
    return True, resolution.path, resolution.version


def _declared_unavailable_plan(manifest: AnalyzerManifest) -> AnalyzerPlan | None:
    """Per-source resolver: a manifest the catalog itself marks unavailable."""
    if not manifest.declared_unavailable:
        return None
    return AnalyzerPlan(
        manifest_id=manifest.id,
        mode="skip",
        reason=f"skipped {manifest.id}: {manifest.declared_unavailable}",
    )


def _sqlfluff_no_dialect_plan(manifest: AnalyzerManifest, repo_root: Path) -> AnalyzerPlan | None:
    """Skip sqlfluff when no dialect is declared — dialect-ambiguous SQL is not reviewable."""
    if manifest.id != "sqlfluff" or has_sqlfluff_dialect(repo_root):
        return None
    return AnalyzerPlan(
        manifest_id=manifest.id,
        mode="skip",
        reason=(
            "skipped sqlfluff: no SQL dialect declared "
            "(.sqlfluff or [tool.sqlfluff] in pyproject.toml)"
        ),
    )


_IN_PROCESS_PLAN_NOTES: dict[str, tuple[str, str]] = {
    tool_id: (IN_PROCESS_VERSION_NOTES[tool_id], IN_PROCESS_CONFIG_NOTE)
    for tool_id in IN_PROCESS_ANALYZER_IDS
}


def _in_process_plan(manifest: AnalyzerManifest, repo_root: Path) -> AnalyzerPlan | None:
    """Per-source resolver for in-process native engines (#38, #393)."""
    if manifest.id not in IN_PROCESS_ANALYZER_IDS:
        return None
    version_note, config_note = _IN_PROCESS_PLAN_NOTES[manifest.id]
    return AnalyzerPlan(
        manifest_id=manifest.id,
        mode="repo-native",
        argv=(manifest.id,),
        cwd=repo_root,
        timeout_s=manifest.timeout_s,
        version_note=version_note,
        config_note=config_note,
    )


@dataclass(frozen=True, slots=True)
class _RepoToolState:
    """Availability + provenance for the repo-native execution source."""

    available: bool
    tool_path: str | None
    tool_version: str | None
    config_note: str | None


def _detect_repo_tool_state(
    manifest: AnalyzerManifest,
    repo_root: Path,
    *,
    repo_has_tool: bool | None,
    repo_tool_path: str | None,
    repo_tool_version: str | None,
) -> tuple[_RepoToolState, AnalyzerPlan | None]:
    """Resolve repo-native tool availability, or an early skip plan on detection failure.

    Detection only runs when the caller left ``repo_has_tool`` unresolved
    (``None``) — the "figure it out" default. An explicit caller-supplied
    boolean (including ``allow_repo_binaries=False`` forcing it to
    ``False``) skips detection entirely and is trusted as-is. On a failed
    detection, type checkers and repo-native-only manifests skip
    immediately with ``resolve_repo_tool``'s own reason — a distinct
    message from the generic type-checker skip later in the ladder.
    """
    if repo_has_tool is not None:
        return _RepoToolState(repo_has_tool, repo_tool_path, repo_tool_version, None), None

    resolution, skip_reason = resolve_repo_tool(
        manifest.id,
        repo_root=repo_root,
        command_binary=_repo_tool_binary(manifest),
    )
    if resolution is None:
        if manifest.id in _TYPE_CHECKER_IDS:
            return (
                _RepoToolState(False, None, None, None),
                AnalyzerPlan(manifest_id=manifest.id, mode="skip", reason=skip_reason),
            )
        if manifest.runtime == "repo-native" and skip_reason and skip_reason.startswith("skipped"):
            return (
                _RepoToolState(False, None, None, None),
                AnalyzerPlan(manifest_id=manifest.id, mode="skip", reason=skip_reason),
            )
        return _RepoToolState(False, None, None, None), None

    return (
        _RepoToolState(
            True,
            repo_tool_path or resolution.path,
            repo_tool_version or resolution.version,
            resolution.config_note,
        ),
        None,
    )


_PRISMA_LINT_FALLBACK_NOTE = (
    "@catalog:prisma-lint-default-rules.yml — conservative fallback ruleset"
)
_GHERKIN_LINT_FALLBACK_NOTE = (
    "@catalog:gherkin-lint-default-config.json — conservative structure-only fallback"
)
_MARKDOWNLINT_FALLBACK_NOTE = (
    "@catalog:markdownlint-default-config.json — conservative fallback; MD060 disabled"
)


def _apply_config_absent_patches(
    manifest_id: str, repo_root: Path, argv: tuple[str, ...]
) -> tuple[tuple[str, ...], str | None]:
    """Return (patched_argv, override_config_note) for tools with config-presence defaults.

    Returns the original argv and ``None`` when no patch applies or the tool's
    config is present.  The override_config_note replaces ``state.config_note``
    only when a non-``None`` value is returned.
    """
    if manifest_id == "phpstan" and not has_phpstan_config(repo_root):
        argv_list = list(argv)
        if FILES_TOKEN in argv_list:
            argv_list.insert(argv_list.index(FILES_TOKEN), "--level=0")
        else:
            argv_list.append("--level=0")
        return tuple(argv_list), None
    if manifest_id == "prisma-lint" and not has_prisma_lint_config(repo_root):
        fallback = str(_CATALOG_DIR / "prisma-lint-default-rules.yml")
        argv_list = list(argv)
        if FILES_TOKEN in argv_list:
            idx = argv_list.index(FILES_TOKEN)
            argv_list[idx:idx] = ["--config", fallback]
        else:
            argv_list.extend(["--config", fallback])
        return tuple(argv_list), _PRISMA_LINT_FALLBACK_NOTE
    if manifest_id == "markdownlint" and not has_markdownlint_config(repo_root):
        fallback = str(_CATALOG_DIR / "markdownlint-default-config.json")
        argv_list = list(argv)
        if FILES_TOKEN in argv_list:
            idx = argv_list.index(FILES_TOKEN)
            argv_list[idx:idx] = ["--config", fallback]
        else:
            argv_list.extend(["--config", fallback])
        return tuple(argv_list), _MARKDOWNLINT_FALLBACK_NOTE
    if manifest_id == "gherkin-lint" and not has_gherkin_lint_config(repo_root):
        fallback = str(_CATALOG_DIR / "gherkin-lint-default-config.json")
        argv_list = list(argv)
        if FILES_TOKEN in argv_list:
            idx = argv_list.index(FILES_TOKEN)
            argv_list[idx:idx] = ["--config", fallback]
        else:
            argv_list.extend(["--config", fallback])
        return tuple(argv_list), _GHERKIN_LINT_FALLBACK_NOTE
    return argv, None


def _with_config_absent_patches(plan: AnalyzerPlan, repo_root: Path) -> AnalyzerPlan:
    """Apply config-absent argv patches after the source ladder has picked a plan."""
    if not plan.argv:
        return plan
    argv, patch_note = _apply_config_absent_patches(plan.manifest_id, repo_root, plan.argv)
    if argv == plan.argv and patch_note is None:
        return plan
    if patch_note is None:
        return replace(plan, argv=argv)
    version_note = plan.version_note
    if version_note is not None:
        base = version_note.split("; config:", 1)[0]
        version_note = f"{base}; config: {patch_note}"
    return replace(plan, argv=argv, config_note=patch_note, version_note=version_note)


def _repo_native_plan(
    manifest: AnalyzerManifest, repo_root: Path, state: _RepoToolState
) -> AnalyzerPlan | None:
    """Per-source resolver: the repo's own binary, once availability is known."""
    if not state.available:
        return None
    argv = tuple(manifest.command)
    if manifest.id == "eslint":
        prefix = _eslint_command_prefix(repo_root)
        if len(prefix) == 2:
            argv = (*prefix, *manifest.command[1:])
        elif len(prefix) == 1:
            argv = (prefix[0], *manifest.command[1:])
    elif state.tool_path and argv and argv[0] == _repo_tool_binary(manifest):
        argv = (state.tool_path, *argv[1:])

    config_note = state.config_note
    version_note = _format_version_note(
        manifest, repo_tool_version=state.tool_version, config_note=config_note
    )
    return AnalyzerPlan(
        manifest_id=manifest.id,
        mode="repo-native",
        argv=argv,
        cwd=repo_root,
        timeout_s=manifest.timeout_s,
        version_note=version_note,
        config_note=config_note,
    )


# Set while a caller's analyzers must not use tools installed in the repository
# for a reason other than the trust tier (a Gemini reviewer's read-only
# checkout); the value is the reason a skipped row reports.
_REPO_TOOLS_WITHHELD: ContextVar[str | None] = ContextVar(
    "mergecraft_repo_tools_withheld", default=None
)


@contextmanager
def withhold_repo_tools(reason: str) -> Iterator[None]:
    """Resolve analyzers without repository-installed tools, reporting ``reason``."""
    token = _REPO_TOOLS_WITHHELD.set(reason)
    try:
        yield
    finally:
        _REPO_TOOLS_WITHHELD.reset(token)


def _type_checker_missing_plan(manifest: AnalyzerManifest) -> AnalyzerPlan | None:
    """Per-source resolver: type checkers are repo-native only (C3/D5) — no substitute."""
    if manifest.id not in _TYPE_CHECKER_IDS:
        return None
    withheld = _REPO_TOOLS_WITHHELD.get()
    if withheld:
        return AnalyzerPlan(
            manifest_id=manifest.id,
            mode="skip",
            reason=(
                f"skipped {manifest.id}: {withheld} "
                "(repo-native only — managed substitute forbidden, C3/D5)"
            ),
        )
    return AnalyzerPlan(
        manifest_id=manifest.id,
        mode="skip",
        reason=(
            f"skipped {manifest.id}: type checker not installed in the repo environment "
            "(repo-native only — managed substitute forbidden, C3/D5)"
        ),
    )


def _ci_result_plan(
    manifest: AnalyzerManifest, repo_root: Path, ci_artifact_available: bool
) -> AnalyzerPlan | None:
    """Per-source resolver: a CI-produced artifact stands in for a local run."""
    if not ci_artifact_available:
        return None
    return AnalyzerPlan(
        manifest_id=manifest.id, mode="ci-result", cwd=repo_root, timeout_s=manifest.timeout_s
    )


def _managed_plan(
    manifest: AnalyzerManifest,
    repo_root: Path,
    *,
    managed_available: bool,
    managed_version: str | None,
) -> AnalyzerPlan | None:
    """Per-source resolver: mergeCraft's own pinned binary."""
    if not (managed_available and manifest.runtime in {"managed", "repo-native"}):
        return None
    version = managed_version or manifest.version
    version_note = f"ran mergeCraft's pinned {manifest.id} {version}; your repo pins none"
    return AnalyzerPlan(
        manifest_id=manifest.id,
        mode="managed",
        argv=tuple(manifest.command),
        cwd=repo_root,
        timeout_s=manifest.timeout_s,
        version_note=version_note,
    )


def _container_plan(
    manifest: AnalyzerManifest, repo_root: Path, container_available: bool
) -> AnalyzerPlan | None:
    """Per-source resolver: a sandboxed container image, last resort before skip."""
    if not (container_available and manifest.runtime == "container"):
        return None
    return AnalyzerPlan(
        manifest_id=manifest.id,
        mode="container",
        argv=tuple(manifest.command),
        cwd=repo_root,
        timeout_s=manifest.timeout_s,
    )


def resolve_analyzer(
    *,
    manifest: AnalyzerManifest,
    repo_root: Path,
    repo_has_tool: bool | None = None,
    ci_artifact_available: bool = False,
    managed_available: bool = False,
    container_available: bool = False,
    repo_tool_path: str | None = None,
    repo_tool_version: str | None = None,
    managed_version: str | None = None,
    allow_repo_binaries: bool = True,
    tier: TrustTier | None = None,
) -> AnalyzerPlan:
    """Resolve D4's preference chain for one manifest.

    The chain normally prefers a binary the repo provides (``.venv/bin``,
    ``node_modules/.bin``, …) over mergeCraft's pinned managed one, for every
    manifest regardless of declared ``runtime``. ``allow_repo_binaries=False``
    removes that step so only the pinned binary can run — what ``shell:
    disabled`` requires, since the working tree is then PR-authored (#35, D5).
    ``tier="untrusted"`` forces the same, whatever ``allow_repo_binaries``
    says: on the untrusted tier nothing under ``repo_root`` is probed or used
    as the analyzer binary.

    The ladder is a small ordered dispatch of per-source resolvers —
    declared-unavailable → sqlfluff-no-dialect → in-process native analyzers →
    repo-native → type-checker-only-skip → managed → container — each either
    producing a plan or yielding (``None``) to the next. Config-absent argv
    patches (phpstan ``--level=0``, prisma-lint fallback ``--config``) apply
    once after the ladder, for any plan that already has argv.
    """
    if not allow_repo_binaries or tier == "untrusted" or _REPO_TOOLS_WITHHELD.get():
        repo_has_tool = False

    plan = _declared_unavailable_plan(manifest)
    if plan is None:
        plan = _sqlfluff_no_dialect_plan(manifest, repo_root)
    if plan is None:
        plan = _in_process_plan(manifest, repo_root)
    if plan is None:
        repo_tool_state, early_skip = _detect_repo_tool_state(
            manifest,
            repo_root,
            repo_has_tool=repo_has_tool,
            repo_tool_path=repo_tool_path,
            repo_tool_version=repo_tool_version,
        )
        if early_skip is not None:
            plan = early_skip
        else:
            resolvers: tuple[Callable[[], AnalyzerPlan | None], ...] = (
                lambda: _repo_native_plan(manifest, repo_root, repo_tool_state),
                lambda: _type_checker_missing_plan(manifest),
                lambda: _ci_result_plan(manifest, repo_root, ci_artifact_available),
                lambda: _managed_plan(
                    manifest,
                    repo_root,
                    managed_available=managed_available,
                    managed_version=managed_version,
                ),
                lambda: _container_plan(manifest, repo_root, container_available),
            )
            for resolver in resolvers:
                plan = resolver()
                if plan is not None:
                    break
    if plan is None:
        plan = AnalyzerPlan(
            manifest_id=manifest.id,
            mode="skip",
            reason=(
                f"skipped {manifest.id}: no repo-native tool, CI artifact, managed binary, "
                "or container runtime available"
            ),
        )
    return _with_config_absent_patches(plan, repo_root)


def expand_analyzer_argv(
    argv: tuple[str, ...] | list[str],
    *,
    repo_root: Path,
    changed_files: list[str],
) -> tuple[str, ...]:
    """Expand ``{files}`` and ``@catalog:`` tokens in a manifest command."""
    repo_root = repo_root.resolve()
    expanded: list[str] = []
    for arg in argv:
        if arg == FILES_TOKEN:
            for rel in changed_files:
                path = Path(rel)
                candidate = path if path.is_absolute() else repo_root / rel
                try:
                    candidate.resolve().relative_to(repo_root)
                except (OSError, RuntimeError, ValueError):
                    continue
                if candidate.is_file():
                    expanded.append(str(candidate))
            continue
        if arg == TRUFFLEHOG_CONFIG_TOKEN:
            expanded.append(str(_CATALOG_DIR / "trufflehog-detectors.txt"))
            continue
        if arg.startswith(_CATALOG_PREFIX):
            template_path = _CATALOG_DIR / arg.removeprefix(_CATALOG_PREFIX)
            expanded.append(template_path.read_text(encoding="utf-8"))
            continue
        expanded.append(arg)
    return tuple(expanded)


def _confine_static_check_files(changed_files: list[str], *, root: Path) -> list[str]:
    """Confine ``{files}`` entries and neutralise option-shaped ones (SX-D6).

    An entry that resolves outside ``root`` is dropped. A relative entry that
    begins with ``-`` would parse as an option, so it is rewritten to a ``./``
    path, which every getopt reads as a filename. No ``--`` separator is
    inserted: gates are often ``make`` targets or wrapper scripts that pass
    ``--`` through as an argument, and some CLIs give it another meaning.
    """
    resolved_root = root.resolve()
    confined: list[str] = []
    for rel in changed_files:
        path = Path(rel)
        candidate = path if path.is_absolute() else resolved_root / rel
        try:
            resolved = candidate.resolve()
            resolved.relative_to(resolved_root)
        except (ValueError, OSError):
            continue
        if not path.is_absolute() and rel.startswith("-"):
            # Option-shaped relative entry: `./-rf` reads as a path to every
            # getopt, with no `--` separator to be reinterpreted downstream.
            confined.append(f"./{rel}")
        else:
            # Same shape ``expand_analyzer_argv`` emits: the confined absolute
            # path, which also cannot parse as an option.
            confined.append(str(resolved))
    return confined


def static_check_plan(
    *,
    name: str,
    command: str,
    root: Path,
    changed_files: list[str] | None = None,
) -> AnalyzerPlan:
    """Build a manifest-less plan for declared ``staticChecks`` gates."""
    from mergecraft.review_checks import FILES_TOKEN

    files = changed_files or []
    argv = shlex.split(command)
    if FILES_TOKEN in argv:
        index = argv.index(FILES_TOKEN)
        argv = [*argv[:index], *_confine_static_check_files(files, root=root), *argv[index + 1 :]]
    return AnalyzerPlan(
        manifest_id=name,
        mode="repo-native",
        argv=tuple(argv),
        cwd=root,
    )


__all__ = [
    "FILES_TOKEN",
    "TRUFFLEHOG_CONFIG_TOKEN",
    "AnalyzerPlan",
    "ExecutionMode",
    "detect_repo_tool",
    "expand_analyzer_argv",
    "resolve_analyzer",
    "static_check_plan",
]
