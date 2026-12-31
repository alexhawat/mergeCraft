"""Bounded, credential-safe acquisition and resolution of review sources (TS3/TS4)."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import unquote, urlparse

from loguru import logger

from mergecraft.diff.sections import render_review_patch
from mergecraft.errors import ConfigurationError
from mergecraft.security.egress import SsrfBlockedError, guard_external_url
from mergecraft.utils.git_hardening import (
    hardened_git_command,
    hardened_repo_toplevel,
    offline_filter_config_pairs,
    run_offline_git,
)
from mergecraft.utils.git_setup import git_env_for_token, scrub_clone_credentials
from mergecraft.utils.offline_diff import (
    DiffMaterialization,
    materialize_diff,
    refuse_option_like_revision,
)
from mergecraft.utils.runtime_artifacts import is_untracked_runtime_artifact
from mergecraft.utils.workspace import register_workspace_root

if TYPE_CHECKING:
    from mergecraft.analyzers.manifest import TrustTier

ALLOWED_SCHEMES = frozenset({"https"})
ALLOWED_HOSTS = frozenset({"github.com", "www.github.com"})

DEFAULT_MAX_BYTES = 500 * 1024 * 1024
DEFAULT_MAX_FILES = 50_000
DEFAULT_DEPTH = 1

_LOCAL_BARE_RE = re.compile(r"\.git$")
_OWNER_REPO_RE = re.compile(r"^[\w.-]+/[\w.-]+$")
_COMMIT_RANGE_RE = re.compile(r"^[\w./^~@{}_-]+\.\.[\w./^~@{}_-]+$")


class SourceResolveError(ValueError):
    """Base error for source acquisition policy violations."""


class CloneUrlError(SourceResolveError):
    """Raised when a clone URL fails scheme or host policy."""


class CloneAuthError(SourceResolveError):
    """Raised when authentication is required or rejected (D10)."""


_CLONE_AUTH_MESSAGE = (
    "authentication required for private repository — saved git credentials are not used; "
    "pass --token, set GH_TOKEN/GITHUB_TOKEN, or run `gh auth login`"
)


class CloneLimitError(SourceResolveError):
    """Raised when a clone exceeds configured size or file-count ceilings."""


@dataclass(frozen=True, slots=True)
class ReviewSource:
    """Remote acquisition descriptor for a third-party tree (TS3)."""

    url: str
    ref: str = "main"
    token: str | None = None
    depth: int = DEFAULT_DEPTH


@dataclass(frozen=True, slots=True)
class AcquiredSource:
    """A bounded tree ready for offline review."""

    path: Path
    workspace_root: Path


def validate_clone_url(url: str) -> None:
    """Reject disallowed schemes, embedded credentials, and non-allowlisted hosts."""
    if _LOCAL_BARE_RE.search(url) and Path(url).exists():
        return
    if url.startswith("git@"):
        msg = "ssh transport is not allowed for third-party clone acquisition"
        raise CloneUrlError(msg)
    parsed = urlparse(url)
    scheme = (parsed.scheme or "").lower()
    if scheme == "ssh":
        msg = "ssh transport is not allowed for third-party clone acquisition"
        raise CloneUrlError(msg)
    if scheme and scheme not in ALLOWED_SCHEMES:
        msg = f"unsupported URL scheme: {scheme!r}"
        raise CloneUrlError(msg)
    if parsed.username or parsed.password:
        msg = "embedded credentials in clone URL are not allowed"
        raise CloneUrlError(msg)
    host = (parsed.hostname or "").lower()
    if host and host not in ALLOWED_HOSTS:
        msg = f"host not allowlisted: {host!r}"
        raise CloneUrlError(msg)
    if scheme in {"http", "https"}:
        try:
            guard_external_url(url if "://" in url else f"https://{url}")
        except SsrfBlockedError as exc:
            raise CloneUrlError(str(exc)) from exc


def _remote_auth_config_pairs(env: dict[str, str] | None) -> tuple[tuple[str, str], ...]:
    """Keep only the run-created HTTP auth header pairs from *env*."""
    if not env:
        return ()
    try:
        count = int(env.get("GIT_CONFIG_COUNT", "0"))
    except ValueError:
        count = 0
    pairs: list[tuple[str, str]] = []
    for index in range(max(0, count)):
        key = env.get(f"GIT_CONFIG_KEY_{index}")
        value = env.get(f"GIT_CONFIG_VALUE_{index}")
        if (
            key is not None
            and value is not None
            and key.lower().startswith("http.")
            and key.lower().endswith(".extraheader")
        ):
            pairs.append((key, value))
    return tuple(pairs)


def _run_git(args: list[str], *, cwd: str, env: dict[str, str] | None = None) -> str:
    filter_pairs = offline_filter_config_pairs(args, cwd=Path(cwd))
    argv, child_env = hardened_git_command(
        args,
        env=env,
        config_pairs=(*filter_pairs, *_remote_auth_config_pairs(env)),
    )
    result = subprocess.run(
        argv,
        cwd=cwd,
        env=child_env,
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )
    if result.returncode != 0:
        err = (result.stderr or result.stdout or "").strip()
        if (
            "Authentication failed" in err
            or "could not read Username" in err
            or "could not read from remote repository" in err
            or "Repository not found" in err
            or "not found" in err.lower()
            or "401" in err
            or "403" in err
            or "404" in err
        ):
            raise CloneAuthError(_CLONE_AUTH_MESSAGE)
        msg = f"git {' '.join(args)} failed ({result.returncode}): {err}"
        raise RuntimeError(msg)
    return result.stdout


def _run_local_git(args: list[str], *, cwd: str) -> str:
    """Run one local-target git command on the offline hardened tier."""
    result = run_offline_git(args, cwd=Path(cwd))
    if result.returncode != 0:
        err = (result.stderr or result.stdout or "").strip()
        msg = f"git {' '.join(args)} failed ({result.returncode}): {err}"
        raise RuntimeError(msg)
    return result.stdout


def resolve_review_root(path: Path) -> Path:
    """Resolve a review --cwd inside a repository to its git work-tree root."""
    if not path.is_dir():
        return path
    return hardened_repo_toplevel(path) or path


def _credential_env(token: str | None) -> dict[str, str]:
    """Build git environment with header-based auth — never URL-embedded (D5)."""
    return git_env_for_token(token or "")


def _redirect_hardening_args() -> list[str]:
    return ["-c", "http.followRedirects=false"]


def _scrub_clone_credentials(repo_dir: Path) -> None:
    scrub_clone_credentials(repo_dir)


def _tree_stats(root: Path) -> tuple[int, int]:
    total_bytes = 0
    file_count = 0
    for dirpath, _dirnames, filenames in os.walk(root, followlinks=False):
        for name in filenames:
            path = Path(dirpath) / name
            if path.is_symlink():
                continue
            file_count += 1
            try:
                total_bytes += path.stat().st_size
            except OSError:
                continue
    return total_bytes, file_count


def _enforce_limits(root: Path, *, max_bytes: int, max_files: int) -> None:
    total_bytes, file_count = _tree_stats(root)
    if total_bytes > max_bytes:
        msg = f"clone size {total_bytes} bytes exceeds ceiling {max_bytes}"
        raise CloneLimitError(msg)
    if file_count > max_files:
        msg = f"clone file count {file_count} exceeds ceiling {max_files}"
        raise CloneLimitError(msg)


def _sanitize_remote_url(url: str) -> str:
    """Return a credential-free remote URL for ``git remote add``."""
    validate_clone_url(url)
    if _LOCAL_BARE_RE.search(url) and Path(url).exists():
        return url
    parsed = urlparse(url)
    host = parsed.hostname or "github.com"
    path = parsed.path or ""
    if not path.endswith(".git"):
        path = f"{path.rstrip('/')}.git"
    return f"https://{host}{path}"


def acquire(
    source: ReviewSource,
    *,
    dest: Path,
    max_bytes: int = DEFAULT_MAX_BYTES,
    max_files: int = DEFAULT_MAX_FILES,
) -> AcquiredSource:
    """Acquire a foreign repository with URL, credential, and size policy (TS3)."""
    refuse_option_like_revision(source.ref, option="--head")
    validate_clone_url(source.url)
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True, exist_ok=True)

    remote_url = _sanitize_remote_url(source.url)
    depth = max(1, min(source.depth, 50))
    env = _credential_env(source.token)
    redirect_args = _redirect_hardening_args()

    try:
        _run_git(["init", "-q"], cwd=str(dest))
        _run_git(["remote", "add", "origin", remote_url], cwd=str(dest))
        fetch_args = [
            *redirect_args,
            "fetch",
            "--depth",
            str(depth),
            "--no-tags",
            "--no-recurse-submodules",
            "--end-of-options",
            "origin",
            source.ref,
        ]
        _run_git(fetch_args, cwd=str(dest), env=env)
        _run_git(["checkout", "-B", source.ref, "FETCH_HEAD"], cwd=str(dest))
    except (RuntimeError, CloneAuthError) as exc:  # fmt: skip
        shutil.rmtree(dest, ignore_errors=True)
        err = str(exc)
        if source.token is None and (
            isinstance(exc, CloneAuthError)
            or "Authentication failed" in err
            or "could not read Username" in err
            or "could not read from remote repository" in err
            or "Repository not found" in err
            or "not found" in err.lower()
            or "401" in err
            or "403" in err
            or "404" in err
        ):
            raise CloneAuthError(_CLONE_AUTH_MESSAGE) from exc
        raise
    finally:
        if dest.exists():
            _scrub_clone_credentials(dest)

    try:
        _enforce_limits(dest, max_bytes=max_bytes, max_files=max_files)
    except CloneLimitError:
        shutil.rmtree(dest, ignore_errors=True)
        raise
    workspace_root = dest.resolve()
    register_workspace_root(str(workspace_root))
    logger.info("acquired review source at {} (ref={})", workspace_root, source.ref)
    return AcquiredSource(path=workspace_root, workspace_root=workspace_root)


def confine_path(workspace_root: Path, relative_path: str | Path) -> Path | None:
    """Resolve ``relative_path`` inside ``workspace_root``; drop escapes (D7)."""
    root = workspace_root.resolve()
    candidate = Path(relative_path)
    try:
        resolved = (
            (root / candidate).resolve() if not candidate.is_absolute() else candidate.resolve()
        )
        resolved.relative_to(root)
    except (OSError, ValueError):  # fmt: skip
        logger.info("dropped path outside workspace: {}", relative_path)
        return None
    if resolved.is_symlink():
        try:
            target = resolved.resolve()
            target.relative_to(root)
        except (OSError, ValueError):  # fmt: skip
            logger.info("dropped symlink escaping workspace: {}", relative_path)
            return None
    return resolved


def filter_confined_paths(workspace_root: Path, paths: list[str]) -> list[str]:
    """Keep only diff paths that remain inside the workspace root (D7)."""
    kept: list[str] = []
    for raw in paths:
        confined = confine_path(workspace_root, raw)
        if confined is None:
            continue
        try:
            confined.relative_to(workspace_root.resolve())
        except ValueError:
            continue
        kept.append(raw)
    return kept


def cli_analyzer_sandbox_applies(*, trust_tier: TrustTier | str, repo_root: Path) -> bool:
    """Return whether the offline CLI path applies analyzer sandbox policy."""
    del repo_root  # trust tier alone drives sandbox policy on the CLI path
    return trust_tier == "untrusted"


@dataclass(frozen=True, slots=True)
class AuthResolution:
    """Resolved GitHub credential for clone acquisition (D10)."""

    token: str | None
    source: str


@dataclass(frozen=True, slots=True)
class SourceResolverSpec:
    """CLI flags that describe which tree and diff to review (TS4)."""

    repo: str | None = None
    head: str | None = None
    base: str | None = None
    staged: bool = False
    unstaged: bool = False
    commit_range: str | None = None
    token: str | None = None
    cwd: Path = field(default_factory=Path.cwd)
    invocation_root: Path = field(default_factory=Path.cwd)


@dataclass(frozen=True, slots=True)
class ResolvedWorkspace:
    """A review workspace after source resolution."""

    cwd: Path
    git_common_dir: Path | None
    cloned: bool
    temp_dir: Path | None = None
    source_identity: str | None = None


def resolve_auth_token(*, explicit: str | None = None) -> AuthResolution:
    """Resolve GitHub auth with D10 precedence."""
    from mergecraft.utils.run_bounds import timeout_for_external_operation

    if explicit:
        return AuthResolution(token=explicit, source="--token")
    for env_var in ("GH_TOKEN", "GITHUB_TOKEN"):
        value = os.environ.get(env_var)
        if value:
            return AuthResolution(token=value, source=env_var)
    try:
        result = subprocess.run(
            ["gh", "auth", "token"],
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout_for_external_operation("http_request"),
        )
    except FileNotFoundError:
        # gh is an optional credential source; public acquisition also works
        # anonymously. Other execution failures retain their diagnostics.
        return AuthResolution(token=None, source="anonymous")
    if result.returncode == 0:
        token = result.stdout.strip()
        if token:
            return AuthResolution(token=token, source="gh auth token")
    return AuthResolution(token=None, source="anonymous")


def parse_commit_range(range_str: str) -> tuple[str, str]:
    """Validate and split a ``left..right`` commit range."""
    cleaned = range_str.strip()
    if not _COMMIT_RANGE_RE.match(cleaned):
        msg = f"malformed commit range: {range_str!r}"
        raise ValueError(msg)
    if any(char in cleaned for char in (";", "|", "&", "$", "`")):
        msg = f"malformed commit range: {range_str!r}"
        raise ValueError(msg)
    left, right = cleaned.split("..", 1)
    return left, right


def resolve_git_common_dir(cwd: Path) -> Path | None:
    """Return the resolved git common directory for linked worktrees (D9)."""
    git_entry = cwd / ".git"
    if not git_entry.exists():
        return None
    try:
        output = _run_local_git(["rev-parse", "--git-common-dir"], cwd=str(cwd.resolve()))
    except RuntimeError:
        return None
    common = (cwd / output.strip()).resolve()
    return common if common.is_dir() else None


def is_registered_git_worktree(cwd: Path) -> bool:
    """Return whether *cwd* is a git-registered worktree, not a forged ``.git`` file.

    Matching ``--git-common-dir`` alone is insufficient: a plain ``.git`` file
    can aim at another repo's metadata directory and inherit its common dir
    without being enrolled in ``git worktree list``.
    """
    resolved = cwd.resolve()
    try:
        output = _run_local_git(["worktree", "list", "--porcelain"], cwd=str(resolved))
    except RuntimeError:
        return False
    for line in output.splitlines():
        if line.startswith("worktree "):
            listed = Path(line.removeprefix("worktree ").strip()).resolve()
            if listed == resolved:
                return True
    return False


def _normalize_remote_repo(repo: str) -> str:
    candidate = repo.strip()
    if _OWNER_REPO_RE.match(candidate):
        owner, name = candidate.split("/", 1)
        return f"https://github.com/{owner}/{name}.git"
    if candidate.startswith("file://"):
        parsed = urlparse(candidate)
        return str(Path(unquote(parsed.path)).resolve())
    if candidate.startswith(("https://", "http://")):
        return candidate
    path = Path(candidate)
    if path.exists():
        return str(path.resolve())
    msg = f"unrecognized repository source: {repo!r}"
    raise SourceResolveError(msg)


def is_remote_source(repo: str) -> bool:
    candidate = repo.strip()
    if candidate.startswith("file://"):
        return True
    if _OWNER_REPO_RE.match(candidate):
        return True
    if candidate.startswith(("https://", "http://")):
        return True
    parsed = urlparse(candidate)
    return bool(parsed.scheme)


def _fetch_remote_ref(
    *,
    ref: str,
    cwd: Path,
    env: dict[str, str],
    depth: int = DEFAULT_DEPTH,
) -> None:
    """Fetch a single remote ref into ``refs/remotes/origin/<ref>``."""
    redirect_args = _redirect_hardening_args()
    _run_git(
        [
            *redirect_args,
            "fetch",
            "--depth",
            str(depth),
            "--no-tags",
            "--end-of-options",
            "origin",
            f"{ref}:refs/remotes/origin/{ref}",
        ],
        cwd=str(cwd),
        env=env,
    )


def _ensure_shared_history(*, cwd: Path, head_ref: str, base_ref: str, env: dict[str, str]) -> None:
    """Deepen both tips within a fixed budget; never substitute endpoint semantics."""
    for depth in (0, 50, 200):
        if depth:
            _fetch_remote_ref(ref=head_ref, cwd=cwd, env=env, depth=depth)
            _fetch_remote_ref(ref=base_ref, cwd=cwd, env=env, depth=depth)
            _enforce_limits(cwd, max_bytes=DEFAULT_MAX_BYTES, max_files=DEFAULT_MAX_FILES)
        try:
            _run_git(["merge-base", "HEAD", f"origin/{base_ref}"], cwd=str(cwd))
            return
        except RuntimeError:
            continue
    msg = "shared history unavailable within the 200-commit acquisition budget; provide a local checkout with sufficient history"
    raise SourceResolveError(msg)


def resolve_workspace(spec: SourceResolverSpec) -> ResolvedWorkspace:
    """Resolve ``--repo`` / ``--cwd`` into a review workspace."""
    if spec.repo is None:
        cwd = spec.cwd.resolve()
        return ResolvedWorkspace(
            cwd=cwd,
            git_common_dir=resolve_git_common_dir(cwd),
            cloned=False,
        )

    repo = spec.repo.strip()
    if is_remote_source(repo):
        if spec.base is not None:
            refuse_option_like_revision(spec.base, option="--base")
        if spec.head is not None:
            refuse_option_like_revision(spec.head, option="--head")
        auth = resolve_auth_token(explicit=spec.token)
        url = _normalize_remote_repo(repo)
        ref = spec.head or "main"
        temp_dir = Path(tempfile.mkdtemp(prefix="mergecraft-source-"))
        pinned_pair = bool(
            re.fullmatch(r"[a-f0-9]{40}", ref) and re.fullmatch(r"[a-f0-9]{40}", spec.base or "")
        )
        acquired = acquire(
            ReviewSource(
                url=url, ref=ref, token=auth.token, depth=2 if pinned_pair else DEFAULT_DEPTH
            ),
            dest=temp_dir,
        )
        auth_env = _credential_env(auth.token)
        comparison_base: str | None = None
        if spec.base and spec.base != ref:
            # A pinned parent is already in the depth-two pack. A second shallow
            # fetch can rewrite the same boundary while Git is resolving it.
            if (
                pinned_pair
                and spec.base
                in _run_git(["show", "-s", "--format=%P", "HEAD"], cwd=str(acquired.path)).split()
            ):
                _run_git(
                    ["update-ref", f"refs/remotes/origin/{spec.base}", spec.base],
                    cwd=str(acquired.path),
                )
            else:
                _fetch_remote_ref(ref=spec.base, cwd=acquired.path, env=auth_env)
            comparison_base = spec.base
        elif spec.head and spec.base is None:
            try:
                advertised = _run_git(
                    [*_redirect_hardening_args(), "ls-remote", "--symref", "origin", "HEAD"],
                    cwd=str(acquired.path),
                    env=auth_env,
                )
                match = re.search(r"^ref: refs/heads/(.+)\tHEAD$", advertised, re.MULTILINE)
                if not match or not (comparison_base := match.group(1)):
                    msg = "Could not determine remote default branch; pass --base explicitly."
                    raise SourceResolveError(msg)
                refuse_option_like_revision(comparison_base, option="--base")
                _fetch_remote_ref(ref=comparison_base, cwd=acquired.path, env=auth_env)
                _run_git(["remote", "set-head", "origin", comparison_base], cwd=str(acquired.path))
            except (RuntimeError, SourceResolveError):
                shutil.rmtree(temp_dir, ignore_errors=True)
                raise
        if comparison_base:
            try:
                _ensure_shared_history(
                    cwd=acquired.path, head_ref=ref, base_ref=comparison_base, env=auth_env
                )
            except (RuntimeError, SourceResolveError):
                shutil.rmtree(temp_dir, ignore_errors=True)
                raise
        return ResolvedWorkspace(
            cwd=acquired.path,
            git_common_dir=resolve_git_common_dir(acquired.path),
            cloned=True,
            temp_dir=temp_dir,
            source_identity=(
                f"{_remote_source_identity(url)}@"
                f"{_run_git(['rev-parse', 'HEAD'], cwd=str(acquired.path)).strip()}"
            ),
        )

    local = Path(repo).expanduser().resolve()
    if not local.exists():
        msg = f"repository path does not exist: {local}"
        raise SourceResolveError(msg)
    return ResolvedWorkspace(
        cwd=local,
        git_common_dir=resolve_git_common_dir(local),
        cloned=False,
    )


def _remote_source_identity(url: str) -> str:
    """Remove credential-bearing URL components from durable provenance only.

    Acquisition still validates the original URL and rejects embedded userinfo.
    Query strings and fragments are not repository identity and may hold tokens.
    """
    # file:// acquisition has already normalized to a literal local path.
    # Its '?' and '#' characters belong to the filename, not URL metadata.
    if not url.startswith(("https://", "http://")):
        return url
    parsed = urlparse(url)
    return parsed._replace(netloc=parsed.netloc.rsplit("@", 1)[-1], query="", fragment="").geturl()


def _require_local_revision_context(workspace: ResolvedWorkspace, spec: SourceResolverSpec) -> None:
    """Reject revision patches whose source context is not the local checkout."""
    if workspace.cloned or spec.staged or spec.unstaged:
        return
    target = parse_commit_range(spec.commit_range)[1] if spec.commit_range else spec.head
    if target is None:
        return
    try:
        current = _run_local_git(
            ["rev-parse", "--verify", "--end-of-options", "HEAD^{commit}"],
            cwd=str(workspace.cwd),
        ).strip()
        requested = _run_local_git(
            ["rev-parse", "--verify", "--end-of-options", f"{target}^{{commit}}"],
            cwd=str(workspace.cwd),
        ).strip()
        dirty = _run_local_git(
            ["status", "--porcelain=v1", "--untracked-files=no"], cwd=str(workspace.cwd)
        ).strip()
        untracked = _run_local_git(
            ["ls-files", "-z", "--others", "--exclude-standard"], cwd=str(workspace.cwd)
        )
    except ConfigurationError:
        raise
    except RuntimeError as exc:
        raise SourceResolveError("cannot resolve the requested local revision") from exc
    has_untracked_source = any(
        path and not is_untracked_runtime_artifact(path) for path in untracked.split("\0")
    )
    if current != requested or dirty or has_untracked_source:
        raise SourceResolveError(
            "explicit local --head/--range requires a clean checkout at the requested head; "
            "select a clean checkout or Git worktree with --cwd/--repo"
        )


def materialize_resolved_diff(
    workspace: ResolvedWorkspace,
    *,
    spec: SourceResolverSpec,
    out_dir: Path,
    diff_file: Path | None = None,
) -> DiffMaterialization:
    """Materialize a diff for a resolved workspace (TS4)."""
    from mergecraft.utils.offline_diff import (
        git_range_diff_with_limitations,
        git_ref_diff_with_limitations,
        git_staged_diff_with_limitations,
        git_uncommitted_diff_with_limitations,
        git_unstaged_diff_with_limitations,
    )

    if diff_file is not None:
        return materialize_diff(
            cwd=workspace.cwd,
            out_dir=out_dir,
            diff_file=diff_file,
            git_dir=workspace.git_common_dir,
        )

    _require_local_revision_context(workspace, spec)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "review.diff"
    base_ref: str | None = None
    coverage_limitations: tuple[str, ...] = ()

    if spec.staged and spec.unstaged:
        text, coverage_limitations = git_uncommitted_diff_with_limitations(cwd=workspace.cwd)
    elif spec.staged:
        text, coverage_limitations = git_staged_diff_with_limitations(cwd=workspace.cwd)
        base_ref = None
    elif spec.unstaged:
        text, coverage_limitations = git_unstaged_diff_with_limitations(cwd=workspace.cwd)
        base_ref = None
    elif spec.commit_range:
        parse_commit_range(spec.commit_range)
        text, coverage_limitations = git_range_diff_with_limitations(
            cwd=workspace.cwd, range_spec=spec.commit_range
        )
        base_ref = spec.commit_range
    elif spec.base and not spec.head and not workspace.cloned:
        return materialize_diff(
            cwd=workspace.cwd, out_dir=out_dir, base=spec.base, git_dir=workspace.git_common_dir
        )
    elif spec.head or spec.base:
        if spec.base:
            base_ref = spec.base
        else:
            from mergecraft.utils.offline_diff import detect_default_base

            base_ref = detect_default_base(
                workspace.cwd,
                git_dir=workspace.git_common_dir,
                include_upstream=False,
            )
        head = "HEAD" if workspace.cloned and spec.head else (spec.head or "HEAD")
        text, coverage_limitations = git_ref_diff_with_limitations(
            cwd=workspace.cwd,
            base=base_ref,
            head=head,
            git_dir=workspace.git_common_dir,
        )
    else:
        return materialize_diff(
            cwd=workspace.cwd,
            out_dir=out_dir,
            base=spec.base,
            git_dir=workspace.git_common_dir,
        )

    if text and not text.endswith("\n"):
        text = f"{text}\n"
    from mergecraft.diff.hidden_text import pointer_limitations

    coverage_limitations += pointer_limitations(text)
    text, notices = render_review_patch(text)
    coverage_limitations += notices
    path.write_bytes(text.encode("utf-8"))
    line_count = 0 if not text.strip() else text.count("\n")
    empty = not text.strip()
    logger.info(
        "» offline diff ready ({} lines{}{})",
        line_count,
        f", base={base_ref}" if base_ref else "",
        f", {len(coverage_limitations)} coverage limitation(s)" if coverage_limitations else "",
    )
    return DiffMaterialization(
        path=path,
        base_ref=base_ref,
        line_count=line_count,
        empty=empty,
        coverage_limitations=coverage_limitations,
    )


__all__ = [
    "DEFAULT_DEPTH",
    "DEFAULT_MAX_BYTES",
    "DEFAULT_MAX_FILES",
    "AcquiredSource",
    "AuthResolution",
    "CloneAuthError",
    "CloneLimitError",
    "CloneUrlError",
    "ResolvedWorkspace",
    "ReviewSource",
    "SourceResolveError",
    "SourceResolverSpec",
    "acquire",
    "cli_analyzer_sandbox_applies",
    "confine_path",
    "filter_confined_paths",
    "is_registered_git_worktree",
    "materialize_resolved_diff",
    "parse_commit_range",
    "resolve_auth_token",
    "resolve_git_common_dir",
    "resolve_workspace",
    "validate_clone_url",
]
