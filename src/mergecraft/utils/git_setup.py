"""Git identity + askpass configuration for agent runs."""

from __future__ import annotations

import atexit
import base64
import contextlib
import errno
import os
import shutil
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from loguru import logger

from mergecraft.utils.git_hardening import git_argv, managed_git_ssl_cainfo

if TYPE_CHECKING:
    from collections.abc import Callable

    from mergecraft.mcp.tool_state import ToolState
    from mergecraft.types import ShellPermission
    from mergecraft.utils.github import GitHubClient

ShellPerm = Literal["disabled", "restricted", "enabled"]

MERGECRAFT_BOT_EMAIL = "226033991+mergecraft[bot]@users.noreply.github.com"
MERGECRAFT_BOT_NAME = "mergecraft[bot]"

# Codex refuses PATH-alias helper binaries when CODEX_HOME is under these roots
# ("Refusing to create helper binaries under temporary dir /tmp"). Keep the
# mergeCraft run temp (and thus $CODEX_HOME) outside them.
_FORBIDDEN_TEMP_ROOTS = ("/tmp", "/private/tmp", "/var/tmp", "/usr/tmp")

_created_paths: set[str] = set()
_run_owned_dirs: set[str] = set()
_temp_dir: str | None = None
_atexit_registered = False
_cleanup_at_exit: dict[str, tuple[str, ...]] = {}
_cleanup_registered = False
_temp_cleanup_callbacks: list[Callable[[], None]] = []


def register_temp_cleanup(callback: Callable[[], None]) -> None:
    """Run *callback* once when the run temporary directory is cleaned up.

    The exit cleanup is registered here too, so the callback runs at exit even
    in a process that never creates a run temporary directory.
    """
    if callback not in _temp_cleanup_callbacks:
        _temp_cleanup_callbacks.append(callback)
    _register_atexit_cleanup()


def _is_under_forbidden_temp(path: Path) -> bool:
    """Return True when ``path`` resolves under a Codex-forbidden temp root."""
    try:
        resolved = path.resolve()
    except OSError:
        return False
    for root in _FORBIDDEN_TEMP_ROOTS:
        try:
            resolved.relative_to(Path(root).resolve())
        except (ValueError, OSError):  # fmt: skip
            continue
        else:
            return True
    return False


def _safe_temp_parent() -> Path | None:
    """Prefer a parent Codex accepts for PATH aliases (not world-writable /tmp)."""
    from mergecraft.config.env import PathsEnv

    candidates = (PathsEnv().temp_parent, os.environ.get("RUNNER_TEMP", ""))
    for raw_candidate in candidates:
        raw = (raw_candidate or "").strip()
        if not raw:
            continue
        candidate = Path(raw)
        if candidate.is_dir() and not _is_under_forbidden_temp(candidate):
            return candidate
    cache = (
        Path(os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache")) / "mergecraft" / "tmp"
    )
    try:
        cache.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    if _is_under_forbidden_temp(cache):
        return None
    return cache


def register_created_path(path: str) -> None:
    """Record a mergeCraft-owned leak-surface path for scoped wipe (W2.4)."""
    try:
        resolved = str(Path(path).resolve())
    except OSError:
        resolved = path
    _created_paths.add(resolved)


def _register_log_drain() -> None:
    """Register loguru queue drain beside temp cleanup (D6)."""
    from mergecraft.utils.log import register_log_drain_at_exit

    register_log_drain_at_exit()


def _register_atexit_cleanup() -> None:
    global _atexit_registered
    if _atexit_registered:
        return
    atexit.register(cleanup_temp_directory)
    _register_log_drain()
    _atexit_registered = True


def _describe_exc(exc: BaseException) -> str:
    """Render an exception for a cleanup warning, naming the errno when known.

    Never includes file contents, tokens or headers — only the exception's
    own text, which the composed log patcher redacts (CR-D10).
    """
    if isinstance(exc, OSError) and exc.errno is not None:
        name = errno.errorcode.get(exc.errno, f"errno {exc.errno}")
        return f"{type(exc).__name__} ({name}): {exc}"
    return f"{type(exc).__name__}: {exc}"


def _warn_rmtree_error(
    _func: object,
    path: str,
    exc_info: tuple[type[BaseException], BaseException, object],
) -> None:
    """``shutil.rmtree(onerror=...)`` callback: warn per failed path, never raise.

    A path that is already absent is *clean* — the goal (absence) is achieved —
    so an ENOENT for a path that no longer exists is silent (CR-D8). Any other
    failure warns once, naming the path.
    """
    exc = exc_info[1] if len(exc_info) > 1 else exc_info[0]
    if _is_already_absent(exc, path):
        return
    logger.warning("» could not remove {}: {}", path, _describe_exc(exc))


def _is_already_absent(exc: BaseException, path: str) -> bool:
    """True when ``exc`` is an ENOENT for a ``path`` that is already gone."""
    is_enoent = isinstance(exc, FileNotFoundError) or (
        isinstance(exc, OSError) and exc.errno == errno.ENOENT
    )
    if not is_enoent:
        return False
    return not os.path.lexists(path)


def _secure_overwrite_file(path: Path) -> None:
    """Overwrite file bytes before unlink (W2.3).

    Best-effort: any ``OSError`` is logged once, naming the path and the errno
    name, and never propagates (CR-D8).
    """
    try:
        size = path.stat().st_size
    except OSError as exc:
        logger.warning("» could not stat {} for secure overwrite: {}", path, _describe_exc(exc))
        return
    try:
        with path.open("r+b") as handle:
            handle.write(b"\x00" * size)
            handle.flush()
    except OSError as exc:
        logger.warning("» could not overwrite {}: {}", path, _describe_exc(exc))


def cleanup_temp_directory() -> None:
    """Remove the run temp dir and scrub credential files (W2.3).

    Best-effort (CR-D8): every failure is logged once, naming the step and the
    path and never a secret, and no failure raises or skips later work.
    """
    global _temp_dir
    callbacks = list(_temp_cleanup_callbacks)
    _temp_cleanup_callbacks.clear()
    for callback in callbacks:
        try:
            callback()
        except Exception as exc:
            logger.warning("» temp cleanup callback failed: {}", _describe_exc(exc))
    target = _temp_dir or os.environ.get("MERGECRAFT_TEMP_DIR")
    if not target:
        return
    root = Path(target)
    askpass = root / "credentials" / "git-askpass.sh"
    if askpass.is_file():
        _secure_overwrite_file(askpass)
        try:
            askpass.unlink()
        except OSError as exc:
            logger.warning("» could not unlink askpass file {}: {}", askpass, _describe_exc(exc))
    if os.path.lexists(target):
        shutil.rmtree(target, onerror=_warn_rmtree_error)
    _temp_dir = None
    residual = [str(path) for path in (askpass, root) if path.exists()]
    if residual:
        logger.warning("» cleanup left residual path(s): {}", ", ".join(residual))


def created_temp_directory() -> str | None:
    """The per-run temp dir :func:`create_temp_directory` made, or ``None``.

    Unlike ``MERGECRAFT_TEMP_DIR``, which an operator may point anywhere, this is
    always a fresh ``mkdtemp`` owned by this run.
    """
    return _temp_dir


def register_run_owned_directory(path: str) -> None:
    """Record a directory this run just created with ``mkdtemp``.

    Only such a directory may be opened to a reviewing agent wholesale: an
    operator-chosen or shared directory can hold credentials and other runs'
    files. Unlike :func:`register_created_path`, this does not schedule a wipe;
    :func:`schedule_directory_cleanup` removes a review's directory at exit.
    """
    _run_owned_dirs.add(str(Path(path).resolve()))


def _remove_scheduled_directories() -> None:
    """``atexit`` hook: remove every directory :func:`schedule_directory_cleanup` queued.

    Entries named in that call's ``keep`` survive, with the directory holding them.
    """
    while _cleanup_at_exit:
        target, keep = _cleanup_at_exit.popitem()
        if not os.path.lexists(target):
            continue
        root = Path(target)
        kept = [root / name for name in keep if os.path.lexists(root / name)]
        if not kept:
            shutil.rmtree(target, onerror=_warn_rmtree_error)
            continue
        for child in root.iterdir():
            if child.name in keep:
                continue
            if child.is_dir() and not child.is_symlink():
                shutil.rmtree(child, onerror=_warn_rmtree_error)
            else:
                try:
                    child.unlink()
                except OSError as exc:
                    if not _is_already_absent(exc, str(child)):
                        logger.warning("» could not remove {}: {}", child, _describe_exc(exc))
        logger.info("» kept review artifact(s): {}", ", ".join(str(path) for path in kept))


def schedule_directory_cleanup(path: str, *, keep: tuple[str, ...] = ()) -> bool:
    """Remove a run-owned review directory at process exit, unless ``MERGECRAFT_KEEP_TMP`` is set.

    The removal waits for exit because the caller still reads and prints paths
    inside the directory (the materialized diff, the evidence packet) after the
    review returns. Any non-empty ``MERGECRAFT_KEEP_TMP`` keeps all of it.

    Args:
        path (str): A directory this run created with ``mkdtemp``.
        keep (tuple[str, ...]): Top-level entry names that hold durable
            artifacts (the evidence directory, the Jev shadow log). When any of
            them exists at exit, only the other entries are removed.

    Returns:
        bool: ``True`` when the removal was scheduled, ``False`` when kept.
    """
    from mergecraft.config.env import PathsEnv

    global _cleanup_registered
    if PathsEnv().keep_tmp:
        logger.info("» MERGECRAFT_KEEP_TMP is set; keeping {}", path)
        return False
    _cleanup_at_exit[str(Path(path).resolve())] = tuple(keep)
    if not _cleanup_registered:
        atexit.register(_remove_scheduled_directories)
        _cleanup_registered = True
    return True


def is_run_owned_directory(path: str) -> bool:
    """Whether ``path`` is a directory registered by :func:`register_run_owned_directory`."""
    try:
        return str(Path(path).resolve()) in _run_owned_dirs
    except OSError:
        return False


_agent_export_dirs: dict[str, str] = {}


def _hand_private_dir_to_agent(path: str) -> None:
    """Give a root-created ``0o700`` directory to the dropped-UID agent, still ``0o700``."""
    if os.getuid() != 0:
        return
    try:
        import pwd

        from mergecraft.utils.privilege import agent_user_name

        pw = pwd.getpwnam(agent_user_name())
    except (ImportError, KeyError):  # fmt: skip
        return
    with contextlib.suppress(OSError):
        os.chown(path, pw.pw_uid, pw.pw_gid)


def agent_export_directory(temp: str) -> Path:
    """The private directory under ``temp`` where tools save output for the agent to read.

    A tool result that is too large to return inline (a historical file from
    ``git show``, an oversized ``git`` output) is saved here and the agent is
    pointed at the file. ``temp`` itself may be operator-chosen or shared, so it
    is never opened to the agent wholesale (#1474); this child is a fresh
    ``mkdtemp`` — never a pre-existing directory or symlink — and is registered
    as run-owned, so a harness can grant exactly it. One directory per ``temp``
    per process; it is removed at exit unless ``MERGECRAFT_KEEP_TMP`` is set.
    """
    import tempfile

    key = str(Path(temp).resolve())
    existing = _agent_export_dirs.get(key)
    if existing and Path(existing).is_dir() and not Path(existing).is_symlink():
        return Path(existing)
    Path(key).mkdir(parents=True, exist_ok=True)
    created = tempfile.mkdtemp(prefix="git-read-", dir=key)
    _hand_private_dir_to_agent(created)
    register_run_owned_directory(created)
    schedule_directory_cleanup(created)
    _agent_export_dirs[key] = created
    return Path(created)


def run_export_directory(tmpdir: str) -> Path:
    """:func:`agent_export_directory` under the temp root the MCP tools write to.

    The tools and the harness permission rules both resolve it here, so the path
    a tool hands the agent is always the path the harness granted.
    """
    return agent_export_directory(os.environ.get("MERGECRAFT_TEMP_DIR") or tmpdir)


def create_temp_directory() -> str:
    import tempfile

    parent = _safe_temp_parent()
    shared = (
        tempfile.mkdtemp(prefix="mergecraft-", dir=str(parent))
        if parent is not None
        else tempfile.mkdtemp(prefix="mergecraft-")
    )
    global _temp_dir
    _temp_dir = shared
    os.environ["MERGECRAFT_TEMP_DIR"] = shared
    register_created_path(shared)
    register_run_owned_directory(shared)
    _prepare_temp_dir_for_agent(shared)
    _register_atexit_cleanup()
    logger.info("» created temp dir at {}", shared)
    return shared


def _prepare_temp_dir_for_agent(path: str) -> None:
    """Make the run temp dir traversable by the dropped-UID agent (W3.4 / Final).

    The directory starts as root-owned ``0o700`` from ``mkdtemp``. Agent CLIs
    (Claude MCP config, Codex/Gemini ``HOME``, …) must read and write under it
    after ``setpriv``. Hand the tree to the agent user at ``0o755``. The
    ``credentials/`` askpass subtree is re-locked to root ``0o700`` when written
    (see :func:`write_askpass_script`) so tokens stay out of agent reach.
    """
    if os.getuid() != 0:
        return
    try:
        import pwd

        from mergecraft.utils.privilege import agent_user_name

        pw = pwd.getpwnam(agent_user_name())
    except (ImportError, KeyError):  # fmt: skip
        return
    with contextlib.suppress(OSError):
        os.chmod(path, 0o755)  # nosec B103 — agent must traverse non-secret temp tree
        os.chown(path, pw.pw_uid, pw.pw_gid)


def _git_config(repo_dir: str, key: str, value: str) -> None:
    subprocess.run(
        git_argv(["config", "--local", key, value]),
        cwd=repo_dir,
        check=False,
        capture_output=True,
        text=True,
    )


def _git_get(repo_dir: str, key: str) -> str:
    try:
        return subprocess.check_output(
            git_argv(["config", "--get", key]),
            cwd=repo_dir,
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
    except (subprocess.CalledProcessError, OSError):  # fmt: skip
        return ""


def _auth_header_prefixes(remote_url: str) -> tuple[str, ...]:
    """Return ``http.<url>`` prefixes that may receive bearer auth headers."""
    normalized = remote_url.strip()
    if normalized.startswith("git@"):
        host = normalized.split("@", 1)[1].split(":", 1)[0]
        return (f"https://{host}/",)
    if normalized.startswith(("http://", "https://")):
        from urllib.parse import urlparse

        parsed = urlparse(normalized)
        if parsed.scheme and parsed.netloc:
            return (f"{parsed.scheme}://{parsed.netloc}/",)
    return ("https://github.com/", "https://api.github.com/")


GIT_AUTH_USERNAME = "x-access-token"


def git_auth_header_value(token: str) -> str:
    """Return the ``Authorization`` header value GitHub's git transport accepts.

    GitHub's git-over-HTTPS endpoint refuses ``Authorization: Bearer <token>``
    with ``remote: invalid credentials`` — ``Bearer`` is the REST API form, not
    the git one. The git transport wants HTTP basic auth carrying the token as
    the *password* under the documented ``x-access-token`` username. That is
    the pair ``actions/checkout`` persists into ``.git/config``, and the pair
    :func:`write_askpass_script` already emits on the askpass path; the
    ``extraHeader`` path sent ``Bearer`` anyway and never authenticated a
    single fetch (issue #544).
    """
    credential = base64.b64encode(f"{GIT_AUTH_USERNAME}:{token}".encode()).decode()
    return f"Authorization: Basic {credential}"


# Env families a mergeCraft git subprocess must never inherit from its parent:
# they inject git config, can write the ``http.extraHeader`` Authorization value
# to a trace file or stderr, or redirect the credential helper / transport.
# Matched by exact name or by prefix, so the numbered ``GIT_CONFIG_KEY_<n>`` /
# ``GIT_CONFIG_VALUE_<n>`` family covers any ``n``. Source: git's documentation
# for ``git-config``, ``gitcredentials`` and ``git``. The operator's *default*
# file-based config (``~/.gitconfig``, the system config) remains in place; only
# env-selected config *sources* are dropped (see
# :data:`GIT_ENV_UNTRUSTED_EXACT_NAMES`).
GIT_ENV_UNTRUSTED_NAMES: tuple[str, ...] = (
    # config injection
    "GIT_CONFIG_PARAMETERS",
    "GIT_CONFIG_COUNT",
    "GIT_CONFIG_KEY_",
    "GIT_CONFIG_VALUE_",
    # tracing that can write the ``http.extraHeader`` Authorization value
    "GIT_TRACE",
    "GIT_TRACE_CURL",
    "GIT_TRACE_CURL_NO_DATA",
    "GIT_TRACE_PACKET",
    "GIT_TRACE_SETUP",
    "GIT_CURL_VERBOSE",
    "GIT_TRACE_REDACT",
    # credential / transport redirection
    "GIT_ASKPASS",
    "SSH_ASKPASS",
    "GIT_SSH",
    "GIT_SSH_COMMAND",
    "GIT_PROXY_COMMAND",
    "GIT_EXEC_PATH",
)

# Config-source selectors: each points git at an arbitrary config file that
# is read before this run's numbered header pairs, so an inherited value can
# install a credential helper, URL rewrite, or HTTP header. Matched exactly so
# the boolean config *disables* (``GIT_CONFIG_NOSYSTEM`` / ``GIT_CONFIG_NOGLOBAL``)
# still pass through. Source: git's documentation for ``git`` / ``git-config``.
GIT_ENV_UNTRUSTED_EXACT_NAMES: tuple[str, ...] = (
    "GIT_CONFIG",
    "GIT_CONFIG_GLOBAL",
    "GIT_CONFIG_SYSTEM",
)


def _is_untrusted_git_env_name(name: str) -> bool:
    """Return whether ``name`` is one of the untrusted git env families."""
    if name in GIT_ENV_UNTRUSTED_EXACT_NAMES:
        return True
    return any(name == entry or name.startswith(entry) for entry in GIT_ENV_UNTRUSTED_NAMES)


def _strip_untrusted_git_env(env: dict[str, str]) -> None:
    """Drop :data:`GIT_ENV_UNTRUSTED_NAMES` from ``env`` in place."""
    for name in [key for key in env if _is_untrusted_git_env_name(key)]:
        del env[name]


def git_env_for_token(token: str, *, remote_url: str = "") -> dict[str, str]:
    """Build git subprocess env with header-based auth — never URL-embedded (D5).

    Ambient env-injected git config (``GIT_CONFIG_*``), trace output and
    credential/transport redirection are dropped from the copied environment on
    both the token and no-token paths, so a git child admits only the names this
    run sets. Env-selected config sources such as ``GIT_CONFIG`` /
    ``GIT_CONFIG_GLOBAL`` / ``GIT_CONFIG_SYSTEM`` are dropped too; the operator's
    default ``~/.gitconfig`` and system config remain in place.
    """
    env = os.environ.copy()
    _strip_untrusted_git_env(env)
    env.pop("GIT_SSL_CAINFO", None)
    managed_ca = managed_git_ssl_cainfo()
    if managed_ca is not None:
        env["GIT_SSL_CAINFO"] = managed_ca
    env["GIT_TERMINAL_PROMPT"] = "0"
    if not token:
        return env
    header = git_auth_header_value(token)
    pairs = [(f"http.{prefix}.extraHeader", header) for prefix in _auth_header_prefixes(remote_url)]
    env["GIT_CONFIG_COUNT"] = str(len(pairs))
    for index, (key, value) in enumerate(pairs):
        env[f"GIT_CONFIG_KEY_{index}"] = key
        env[f"GIT_CONFIG_VALUE_{index}"] = value
    return env


# Relative paths under a checkout whose contents must never reach tool output.
# Keep aligned with :func:`scrub_clone_credentials` — if scrub removes a key
# from ``.git/config``, the reviewer must not read it back through a tool.
_REVIEWER_DENIED_RELATIVE_PATHS: tuple[str, ...] = (".git/config", ".git/credentials")
# Subdirectory of the run temp dir where :func:`write_askpass_script` stores helpers.
ASKPASS_CREDENTIALS_DIRNAME = "credentials"


def reviewer_denied_relative_paths() -> tuple[str, ...]:
    """Repo-relative paths the git and shell tools must never read (plan 13 / D10)."""
    return _REVIEWER_DENIED_RELATIVE_PATHS


def reviewer_askpass_credentials_dir(tmpdir: str) -> Path:
    """Return the askpass credential tree root for a run temp directory."""
    return Path(tmpdir) / ASKPASS_CREDENTIALS_DIRNAME


def scrub_clone_credentials(repo_dir: Path | str) -> None:
    """Remove credential material from a clone's local git config after fetch (D5)."""
    import re

    root = Path(repo_dir)
    for key in (
        "http.extraHeader",
        "credential.helper",
        "credential.username",
        "credential.useHttpPath",
    ):
        subprocess.run(
            git_argv(["config", "--local", "--unset-all", key]),
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        )
    config_path = root / ".git" / "config"
    if not config_path.is_file():
        return
    text = config_path.read_text(encoding="utf-8")
    scrubbed = re.sub(
        r"(?im)^\s*extraHeader\s*=.*authorization:.*$",
        "",
        text,
    )
    if scrubbed != text:
        config_path.write_text(scrubbed, encoding="utf-8")


def write_askpass_script(tmpdir: str, token: str) -> str:
    """Write a GIT_ASKPASS helper returning ``x-access-token`` + the token.

    Git invokes ``GIT_ASKPASS`` twice — once for the username prompt, once for the
    password — passing the prompt text as ``$1``. Returning the token for *both*
    yields ``https://<token>:<token>@github.com``, which GitHub accepts only
    intermittently (token-as-username is not the documented form) and otherwise
    rejects with ``remote: invalid credentials``. Emit the documented pair
    instead: username ``x-access-token``, password ``<token>``.
    """
    # The token becomes shell text, so reject anything that could end the
    # quoted word or add a line; never echo the token in the error (#1260).
    if any(ord(char) < 0x20 or ord(char) == 0x7F for char in token):
        msg = "git token contains control characters; refusing to write askpass script"
        raise ValueError(msg)
    quoted_token = "'" + token.replace("'", "'\\''") + "'"
    path = Path(tmpdir) / "credentials"
    path.mkdir(mode=0o700, exist_ok=True)
    path.chmod(0o700)
    # Parent temp dir may be agent-owned (see ``_prepare_temp_dir_for_agent``);
    # secrets must stay root-only even when the agent can traverse the parent.
    if os.getuid() == 0:
        with contextlib.suppress(OSError):
            os.chown(path, 0, 0)
    askpass = path / "git-askpass.sh"
    askpass.write_text(
        "#!/bin/sh\n"
        "# generated by mergecraft — do not commit\n"
        'case "$1" in\n'
        f"  Username*) echo '{GIT_AUTH_USERNAME}' ;;\n"
        f"  *) printf '%s\\n' {quoted_token} ;;\n"
        "esac\n",
        encoding="utf-8",
    )
    askpass.chmod(0o600)
    if os.getuid() == 0:
        with contextlib.suppress(OSError):
            os.chown(askpass, 0, 0)
    register_created_path(str(askpass))
    return str(askpass)


def setup_git(
    *,
    git_token: str,
    owner: str,
    name: str,
    tool_state: ToolState,
    shell: ShellPerm | ShellPermission = "restricted",
    tmpdir: str | None = None,
    octokit: GitHubClient | None = None,
) -> None:
    """Configure git identity and askpass for the primary working tree."""
    from mergecraft.mcp.tool_state import primary_repo_state, require_repo_state

    repo_dir = os.getcwd()
    try:
        repo_state = require_repo_state(tool_state, owner, name)
    except RuntimeError:
        repo_state = primary_repo_state(tool_state)
    repo_state.dir = repo_dir

    logger.info("» setting up git configuration...")
    current_email = _git_get(repo_dir, "user.email")
    should_set = (
        not current_email or current_email == "github-actions[bot]@users.noreply.github.com"
    )
    if should_set:
        _git_config(repo_dir, "user.email", MERGECRAFT_BOT_EMAIL)
        _git_config(repo_dir, "user.name", MERGECRAFT_BOT_NAME)
        logger.debug("» git user configured (using defaults)")
    else:
        logger.debug("» git user already configured ({}), skipping", current_email)

    # ``shell=enabled`` is the only mode that allows git hooks to run (W3.2).
    if shell != "enabled":
        _git_config(repo_dir, "core.hooksPath", "/dev/null")
        logger.debug("» git hooks disabled (shell={})", shell)

    from mergecraft.utils.workspace import register_workspace_root

    register_workspace_root(repo_dir)

    temp = tmpdir or os.environ.get("MERGECRAFT_TEMP_DIR") or create_temp_directory()
    # Write then immediately shred: retained askpass on disk is residual attack
    # surface for root-UID MCP ``shell=restricted`` (Thermos Final). Auth is
    # brokered per-op via MCP git ``http.extraHeader`` — never ``GIT_ASKPASS``.
    askpass = write_askpass_script(temp, git_token)
    askpass_path = Path(askpass)
    if askpass_path.is_file():
        _secure_overwrite_file(askpass_path)
        try:
            askpass_path.unlink()
        except OSError as exc:
            logger.warning(
                "» could not unlink askpass file {}: {}", askpass_path, _describe_exc(exc)
            )
    os.environ["GIT_TERMINAL_PROMPT"] = "0"
    from mergecraft.utils.git_hardening import read_remote_origin_url

    try:
        push_url = read_remote_origin_url(repo_dir)
    except RuntimeError:
        # Match actions/checkout: origin URL without a .git suffix.
        push_url = f"https://github.com/{owner}/{name}"
    repo_state.push_url = push_url
    logger.info("» git credentials brokered for {}", f"{owner}/{name}")

    _ = octokit  # reserved for future remote probes


def wipe_runner_leak_surface() -> None:
    """Remove only mergeCraft-registered leak-surface paths (W2.4).

    Never deletes the active run temp dir (``MERGECRAFT_TEMP_DIR`` /
    ``_temp_dir``): ``main`` creates that directory before this wipe runs, and
    ``cleanup_temp_directory`` owns its lifecycle. Wiping it here left
    ``setup_git`` / askpass with a missing parent (Action-image E2E / W11).
    """
    preserve: set[str] = set()
    for env_var in (
        "GITHUB_OUTPUT",
        "GITHUB_ENV",
        "GITHUB_PATH",
        "GITHUB_STATE",
        "GITHUB_STEP_SUMMARY",
    ):
        path = os.environ.get(env_var)
        if path:
            try:
                preserve.add(str(Path(path).resolve()))
            except OSError:
                preserve.add(path)

    active_temp = _temp_dir or os.environ.get("MERGECRAFT_TEMP_DIR")
    if active_temp:
        try:
            preserve.add(str(Path(active_temp).resolve()))
        except OSError:
            preserve.add(active_temp)

    wiped: list[str] = []

    def try_unlink(path: Path) -> None:
        try:
            resolved = str(path.resolve())
        except OSError:
            resolved = str(path)
        if resolved in preserve or str(path) in preserve:
            return
        # Also preserve anything nested under the active run temp dir.
        if active_temp:
            try:
                path.resolve().relative_to(Path(active_temp).resolve())
            except (ValueError, OSError):  # fmt: skip
                pass
            else:
                return
        if resolved not in _created_paths and str(path) not in _created_paths:
            return
        if not os.path.lexists(str(path)):
            # Already gone — the wipe's goal (absence) is achieved, not a
            # failure, so nothing is logged (CR-D8).
            _created_paths.discard(resolved)
            _created_paths.discard(str(path))
            return
        try:
            if path.is_dir():
                shutil.rmtree(path, onerror=_warn_rmtree_error)
            else:
                _secure_overwrite_file(path)
                path.unlink(missing_ok=True)
            wiped.append(str(path))
            _created_paths.discard(resolved)
            _created_paths.discard(str(path))
        except OSError as exc:
            logger.warning("» could not wipe leak-surface path {}: {}", path, _describe_exc(exc))

    for registered in list(_created_paths):
        try_unlink(Path(registered))

    if wiped:
        logger.info("» wiped {} leak-surface file(s) from $RUNNER_TEMP", len(wiped))


__all__ = [
    "ASKPASS_CREDENTIALS_DIRNAME",
    "GIT_AUTH_USERNAME",
    "MERGECRAFT_BOT_EMAIL",
    "MERGECRAFT_BOT_NAME",
    "cleanup_temp_directory",
    "create_temp_directory",
    "git_auth_header_value",
    "git_env_for_token",
    "register_created_path",
    "register_temp_cleanup",
    "reviewer_askpass_credentials_dir",
    "reviewer_denied_relative_paths",
    "scrub_clone_credentials",
    "setup_git",
    "wipe_runner_leak_surface",
    "write_askpass_script",
]
