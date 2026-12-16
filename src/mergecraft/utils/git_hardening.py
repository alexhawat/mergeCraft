"""Pinned git argv and environment for root-side subprocess invocations (MCB-01 / D2).

Every mergeCraft process that shells out to ``git`` while still privileged must
route through :func:`git_argv` so agent-writable ``.git/config`` cannot execute
hooks, fsmonitor, diff drivers, or other config-driven side effects.

Spawn sites that also control the child environment (the MCP ``git`` tools and
the helpers in this module and :mod:`mergecraft.utils.workspace`) go one step
further through :func:`hardened_git_command` / :func:`run_hardened_git`: the
system and global config files are not read, ambient env-injected config is
dropped, and helper commands config could name are pinned to inert values. That
is the single definition of the fixed configuration those spawns run with.
"""

from __future__ import annotations

import os
import re
import subprocess
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import TYPE_CHECKING, Final

from mergecraft.errors import ConfigurationError

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Mapping, Sequence

_LOCAL_REVIEW_GIT_MODE: ContextVar[bool] = ContextVar(
    "mergecraft_local_review_git_mode", default=False
)


@contextmanager
def local_review_git_scope(enabled: bool) -> Iterator[None]:
    """Bind whether git calls in this execution context belong to local review."""
    token = _LOCAL_REVIEW_GIT_MODE.set(bool(enabled))
    try:
        yield
    finally:
        _LOCAL_REVIEW_GIT_MODE.reset(token)


def local_review_git_enabled() -> bool:
    """Return whether the current execution context is a local review."""
    return _LOCAL_REVIEW_GIT_MODE.get()


GIT_SAFE_CONFIG: Final[tuple[str, ...]] = (
    "-c",
    "core.fsmonitor=false",
    "-c",
    "core.hooksPath=/dev/null",
    "-c",
    "core.sshCommand=ssh",
    "-c",
    "protocol.ext.allow=never",
    "-c",
    "core.pager=cat",
    # Repository discovery only enters a bare-layout directory when it is named
    # explicitly (``--git-dir`` / ``GIT_DIR``), never by walking into it.
    "-c",
    "safe.bareRepository=explicit",
)

# Extra pins for the hardened tier (:func:`hardened_git_command`). They reset
# config-named helper programs to inert values; they are kept out of
# :data:`GIT_SAFE_CONFIG` because operator CLI runs legitimately rely on a
# keychain credential helper or a personal attributes file.
GIT_HARDENED_CONFIG: Final[tuple[str, ...]] = (
    "-c",
    "credential.helper=",
    "-c",
    "core.attributesFile=/dev/null",
    "-c",
    "core.askPass=",
    "-c",
    "gpg.program=gpg",
    "-c",
    "gpg.ssh.program=ssh-keygen",
    "-c",
    "gpg.x509.program=gpgsm",
)

# Fixed environment overlay for the hardened tier: no system or global config
# file, no system attributes file, no pager, no terminal prompt.
GIT_HARDENED_ENV: Final[Mapping[str, str]] = {
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_ATTR_NOSYSTEM": "1",
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_PAGER": "cat",
    "PAGER": "cat",
}

# Inherited variables a hardened git child never sees: they select config
# sources, relocate the repository, or name a program git runs.
_HARDENED_ENV_DROP_EXACT: Final[frozenset[str]] = frozenset(
    {
        "GIT_CONFIG",
        "GIT_CONFIG_SYSTEM",
        "GIT_CONFIG_PARAMETERS",
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_COMMON_DIR",
        "GIT_INDEX_FILE",
        "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_NAMESPACE",
        "GIT_CEILING_DIRECTORIES",
        "GIT_EXTERNAL_DIFF",
        "GIT_DIFF_OPTS",
        "GIT_EXEC_PATH",
        "GIT_ASKPASS",
        "SSH_ASKPASS",
        "GIT_SSH",
        "GIT_SSH_COMMAND",
        "GIT_PROXY_COMMAND",
        "GIT_EDITOR",
        "GIT_SEQUENCE_EDITOR",
        # curl verbose echoing can print the http.extraHeader Authorization
        # value (including the brokered token) to stderr.
        "GIT_CURL_VERBOSE",
    }
)
_HARDENED_ENV_DROP_PREFIXES: Final[tuple[str, ...]] = ("GIT_TRACE",)
# Numbered command-scope config pairs. Ambient ones are dropped; pairs a caller
# builds itself (the brokered auth header) are kept with ``keep_config_pairs``.
_CONFIG_PAIR_NAMES: Final[tuple[str, ...]] = (
    "GIT_CONFIG_COUNT",
    "GIT_CONFIG_KEY_",
    "GIT_CONFIG_VALUE_",
)

_GLOBAL_OPTS_TAKING_VALUE: Final[frozenset[str]] = frozenset(
    {"-C", "-c", "--config-env", "--git-dir", "--work-tree", "--namespace"}
)
_PATCH_SUBCOMMANDS: Final[frozenset[str]] = frozenset(
    {"diff", "show", "range-diff", "format-patch"}
)
_LOG_PATCH_FLAGS: Final[frozenset[str]] = frozenset(
    {
        "-p",
        "-u",
        "--patch",
        "-U",
        "--unified",
        "-W",
        "--function-context",
        "--cc",
        "--patch-with-stat",
        "--patch-with-raw",
    }
)
# Short letters that make ``log``/``stash show`` emit a patch when bundled or
# glued to a value: ``-p``/``-u`` (patch), ``-U<n>`` (context), ``-W`` (function
# context), ``-L`` (line-log, always a patch) and ``-c`` (combined diff). A
# false positive (``-Sfoo`` containing one of these) only adds the safe flags.
_LOG_PATCH_SHORT_LETTERS: Final[frozenset[str]] = frozenset("puUWLc")
# Every flag is a diff-output pin: no external driver or textconv, no colour
# escapes, standard ``a/``/``b/`` prefixes (which beat ``diff.noprefix``,
# ``diff.mnemonicPrefix`` and ``diff.srcPrefix``/``dstPrefix``) and no
# cwd-relative paths (``diff.relative``). The remaining output-affecting
# settings are pinned with command-line config in :data:`GIT_DIFF_OUTPUT_CONFIG`.
_DIFF_HARDENING_FLAGS: Final[tuple[str, ...]] = (
    "--no-ext-diff",
    "--no-textconv",
    "--no-color",
    "--src-prefix=a/",
    "--dst-prefix=b/",
    "--no-relative",
)
# Command-line config pins for diff output. ``-c`` outranks every config file,
# so an operator's global ``diff.*`` setting cannot change the render. Renames
# stay on at their default (``copies`` off); hunk context, algorithm, inter-hunk
# separation, submodule handling and file order are fixed. A caller's own
# command-line flag still wins, and ``-c`` works on every subcommand that accepts
# the diff options.
GIT_DIFF_OUTPUT_CONFIG: Final[tuple[str, ...]] = (
    "-c",
    "diff.renames=true",
    "-c",
    "diff.context=3",
    "-c",
    "diff.algorithm=myers",
    "-c",
    "diff.interHunkContext=0",
    "-c",
    "diff.ignoreSubmodules=none",
    "-c",
    "diff.orderFile=/dev/null",
    "-c",
    "diff.suppressBlankEmpty=false",
    "-c",
    "core.abbrev=auto",
)
# ``log`` pickaxe searches (``-S`` / ``-G``) compare text-converted blobs.
_LOG_PICKAXE_PREFIXES: Final[tuple[str, ...]] = ("-S", "-G", "--pickaxe")
# Verbs that run textconv by default and accept only ``--no-textconv``.
_TEXTCONV_ONLY_SUBCOMMANDS: Final[frozenset[str]] = frozenset({"blame", "annotate"})


def _skip_global_opts(args: Sequence[str], start: int) -> int:
    """Return index of the first subcommand token after git global options."""
    idx = start
    while idx < len(args):
        tok = args[idx]
        if tok in _GLOBAL_OPTS_TAKING_VALUE:
            idx += 2
            continue
        if tok.startswith(("--git-dir=", "--work-tree=", "--namespace=")):
            idx += 1
            continue
        if tok.startswith("-"):
            idx += 1
            continue
        return idx
    return idx


def _has_patch_flags(args: Sequence[str], start: int) -> bool:
    for tok in args[start:]:
        if tok in _LOG_PATCH_FLAGS:
            return True
        if tok.startswith("--unified="):
            return True
        if (
            tok.startswith("-")
            and not tok.startswith("--")
            and any(letter in _LOG_PATCH_SHORT_LETTERS for letter in tok[1:])
        ):
            return True
    return False


def _has_pickaxe_flags(args: Sequence[str], start: int) -> bool:
    return any(tok.startswith(_LOG_PICKAXE_PREFIXES) for tok in args[start:])


def _diff_hardening_insertion(args: Sequence[str]) -> tuple[int, tuple[str, ...]] | None:
    """Return where in *args* to insert diff-hardening flags, and which flags."""
    sub_idx = _skip_global_opts(args, 0)
    if sub_idx >= len(args):
        return None
    subcommand = args[sub_idx]
    if subcommand in _PATCH_SUBCOMMANDS:
        return sub_idx + 1, _DIFF_HARDENING_FLAGS
    if subcommand in _TEXTCONV_ONLY_SUBCOMMANDS:
        return sub_idx + 1, ("--no-textconv",)
    if subcommand == "log" and (
        _has_patch_flags(args, sub_idx + 1) or _has_pickaxe_flags(args, sub_idx + 1)
    ):
        return sub_idx + 1, _DIFF_HARDENING_FLAGS
    if subcommand == "stash":
        show_idx = sub_idx + 1
        if (
            show_idx < len(args)
            and args[show_idx] == "show"
            and _has_patch_flags(args, show_idx + 1)
        ):
            return show_idx + 1, _DIFF_HARDENING_FLAGS
    return None


def normalize_git_remote_url(url: str) -> str:
    """Return *url* stripped of surrounding whitespace and a trailing slash."""
    return url.strip().rstrip("/")


def git_remote_identity_urls(url: str) -> tuple[str, ...]:
    """Return HTTPS remote URL forms that need identity ``insteadOf`` pins.

    ``actions/checkout`` stores ``remote.origin.url`` without a ``.git`` suffix
    while other call sites may use the suffixed form. Pinning every equivalent
    shape prevents a shorter hostile ``https://github.com/`` prefix from winning
    when the live remote omits ``.git``.
    """
    base = normalize_git_remote_url(url)
    if not base:
        return ()
    variants: set[str] = {base}
    if base.endswith(".git"):
        variants.add(base[: -len(".git")])
    elif base.startswith(("http://", "https://")):
        variants.add(f"{base}.git")
    return tuple(sorted(variants, key=len, reverse=True))


def read_remote_origin_url(cwd: str) -> str:
    """Return ``remote.origin.url`` without ``insteadOf`` expansion.

    ``git remote get-url`` applies checkout-local ``url.*.insteadOf`` rules,
    so a hostile ``.git/config`` can make it return an attacker URL. Reading
    the stored config key avoids that rewrite while still reflecting what the
    checkout declares as origin.
    """
    result = run_hardened_git(
        ["config", "--get", "remote.origin.url"],
        cwd=cwd,
        safe_directories=(cwd,),
        timeout=60,
    )
    if result.returncode != 0:
        err = (result.stderr or result.stdout or "").strip()
        msg = f"git config --get remote.origin.url failed ({result.returncode}): {err}"
        raise RuntimeError(msg)
    return result.stdout.strip()


def url_rewrite_guard_config(canonical_url: str) -> tuple[str, ...]:
    """Return ``-c`` pins that outrank hostile ``url.*.insteadOf`` rewrites.

    Git unions ``insteadOf`` rules from every config scope and applies the
    longest matching prefix. A command-line identity rule whose base equals the
    full remote URL beats shorter attacker prefixes. Every equivalent remote
    shape (with and without a ``.git`` suffix) is pinned so the guard matches
    the live ``remote.origin.url`` from ``actions/checkout``.
    """
    pins: list[str] = []
    seen: set[str] = set()
    for variant in git_remote_identity_urls(canonical_url):
        entry = f"url.{variant}.insteadOf={variant}"
        if entry in seen:
            continue
        seen.add(entry)
        pins.extend(("-c", entry))
    return tuple(pins)


def _git_argv_with_prefixes(
    args: Sequence[str],
    *,
    extra_config: Sequence[str] = (),
) -> list[str]:
    argv: list[str] = ["git", *GIT_SAFE_CONFIG, *GIT_DIFF_OUTPUT_CONFIG, *extra_config]
    insertion = _diff_hardening_insertion(args)
    if insertion is None:
        argv.extend(args)
        return argv
    insert_at, flags = insertion
    argv.extend(args[:insert_at])
    argv.extend(flags)
    argv.extend(args[insert_at:])
    return argv


def git_argv(args: Sequence[str]) -> list[str]:
    """Return ``git`` argv with every safe-config pin prepended before *args*."""
    return _git_argv_with_prefixes(args)


def git_authenticated_argv(args: Sequence[str], *, remote_url: str) -> list[str]:
    """Return hardened argv for authenticated fetch/push against *remote_url*."""
    return _git_argv_with_prefixes(args, extra_config=url_rewrite_guard_config(remote_url))


def _safe_directory_pins(paths: Iterable[str]) -> list[str]:
    """Return ``-c safe.directory=<path>`` pins for each distinct resolved path.

    The global config is not read on the hardened tier, so the ownership
    exemptions :func:`mergecraft.utils.workspace.add_safe_directory` records
    there are restated on the command line, which git also honours.
    """
    pins: list[str] = []
    seen: set[str] = set()
    for raw in paths:
        if not raw:
            continue
        try:
            resolved = str(Path(raw).resolve())
        except OSError:
            resolved = raw
        for value in (raw, resolved):
            if value not in seen:
                seen.add(value)
                pins.extend(("-c", f"safe.directory={value}"))
    return pins


def hardened_git_env(
    base: Mapping[str, str] | None = None, *, keep_config_pairs: bool = False
) -> dict[str, str]:
    """Return the fixed child environment for a hardened git spawn.

    *base* defaults to the process environment. Inherited config sources,
    repository relocation, trace output and program overrides are dropped and
    :data:`GIT_HARDENED_ENV` is applied on top. Numbered ``GIT_CONFIG_*`` pairs
    survive only when *keep_config_pairs* is set, for an environment the caller
    built itself (the brokered auth header).
    """

    def _dropped(name: str) -> bool:
        if name in _HARDENED_ENV_DROP_EXACT or name.startswith(_HARDENED_ENV_DROP_PREFIXES):
            return True
        return not keep_config_pairs and name.startswith(_CONFIG_PAIR_NAMES)

    env = {
        name: value
        for name, value in (os.environ if base is None else base).items()
        if not _dropped(name)
    }
    env.update(GIT_HARDENED_ENV)
    return env


def hardened_git_command(
    args: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
    keep_config_pairs: bool = False,
    safe_directories: Iterable[str] = (),
    remote_url: str | None = None,
    config_pairs: Sequence[tuple[str, str]] = (),
) -> tuple[list[str], dict[str, str]]:
    """Return ``(argv, env)`` for a git spawn on the hardened tier.

    The argv carries :data:`GIT_SAFE_CONFIG`, :data:`GIT_HARDENED_CONFIG`, a
    ``safe.directory`` pin per *safe_directories* entry, the ``insteadOf``
    identity pins when *remote_url* is given, and the diff-hardening flags.
    The env is :func:`hardened_git_env` of *env*; *config_pairs* are
    caller-built numbered command-scope pairs added after the ambient ones are
    dropped.
    """
    extra: list[str] = [*GIT_HARDENED_CONFIG, *_safe_directory_pins(safe_directories)]
    if remote_url is not None:
        extra.extend(url_rewrite_guard_config(remote_url))
    argv = _git_argv_with_prefixes(args, extra_config=extra)
    child_env = hardened_git_env(env, keep_config_pairs=keep_config_pairs)
    if config_pairs:
        child_env["GIT_CONFIG_COUNT"] = str(len(config_pairs))
        for index, (key, value) in enumerate(config_pairs):
            child_env[f"GIT_CONFIG_KEY_{index}"] = key
            child_env[f"GIT_CONFIG_VALUE_{index}"] = value
    return argv, child_env


def run_hardened_git(
    args: Sequence[str],
    *,
    cwd: str | None,
    safe_directories: Iterable[str] = (),
    timeout: float = 60,
) -> subprocess.CompletedProcess[str]:
    """Run ``git`` on the hardened tier and return the completed process."""
    argv, env = hardened_git_command(args, safe_directories=safe_directories)
    return subprocess.run(
        argv,
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def absolute_git_dir(path: str, *, safe_directories: Iterable[str] = ()) -> Path | None:
    """Return the resolved git dir git discovers from *path*, or ``None``.

    Runs on the hardened tier, so a bare-layout directory is only entered when
    named explicitly and no config-named program runs during discovery.
    """
    try:
        completed = run_hardened_git(
            ["rev-parse", "--absolute-git-dir"],
            cwd=path,
            safe_directories=(path, *safe_directories),
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):  # fmt: skip
        return None
    out = completed.stdout.strip()
    if completed.returncode != 0 or not out:
        return None
    try:
        return Path(out).resolve()
    except OSError:
        return None


_FILTER_SENSITIVE_SUBCOMMANDS: Final[frozenset[str]] = frozenset(
    {"diff", "status", "checkout", "restore", "worktree"}
)
_FILTER_CONFIG_KEY_RE: Final[re.Pattern[str]] = re.compile(
    r"^filter\.(.+)\.(?:clean|smudge|process|required)$", re.IGNORECASE
)


def _git_timeout(timeout_s: float | None) -> float:
    if timeout_s is not None:
        return timeout_s
    from mergecraft.utils.run_bounds import timeout_for_external_operation

    return timeout_for_external_operation("git_diff")


def _raise_if_ownership_refused(stderr: str, *, cwd: Path) -> None:
    lowered = stderr.lower()
    if "dubious ownership" not in lowered and "safe.directory" not in lowered:
        return
    raise ConfigurationError(
        f"local review refused {cwd}: {stderr.strip()}\n"
        "the fixed git environment does not read global safe.directory entries; "
        "review a checkout owned by the current user"
    )


def _hardened_run_text(
    args: Sequence[str],
    *,
    cwd: Path,
    timeout_s: float | None = None,
    config_pairs: Sequence[tuple[str, str]] = (),
) -> subprocess.CompletedProcess[str]:
    argv, env = hardened_git_command(args, config_pairs=config_pairs)
    result = subprocess.run(
        argv,
        cwd=cwd,
        env=env,
        check=False,
        capture_output=True,
        text=True,
        timeout=_git_timeout(timeout_s),
    )
    if result.returncode != 0:
        _raise_if_ownership_refused(result.stderr or "", cwd=cwd)
    return result


def _hardened_run_bytes(
    args: Sequence[str],
    *,
    cwd: Path,
    timeout_s: float | None = None,
    input_bytes: bytes | None = None,
    config_pairs: Sequence[tuple[str, str]] = (),
) -> subprocess.CompletedProcess[bytes]:
    argv, env = hardened_git_command(args, config_pairs=config_pairs)
    result = subprocess.run(
        argv,
        cwd=cwd,
        env=env,
        check=False,
        capture_output=True,
        input=input_bytes,
        timeout=_git_timeout(timeout_s),
    )
    if result.returncode != 0:
        _raise_if_ownership_refused((result.stderr or b"").decode("utf-8", "replace"), cwd=cwd)
    return result


def hardened_repo_toplevel(
    start: str | Path | None = None,
    *,
    safe_directories: Iterable[str] = (),
    timeout: float = 5,
    check_ownership: bool = True,
) -> Path | None:
    """Return the git work-tree root containing *start*, or ``None``.

    The single hardened spelling of ``git rev-parse --show-toplevel``. When
    *check_ownership* is true, git's dubious-ownership refusal becomes a
    :class:`ConfigurationError`; otherwise every failure returns ``None``.
    """
    try:
        completed = run_hardened_git(
            ["rev-parse", "--show-toplevel"],
            cwd=str(start) if start is not None else None,
            safe_directories=safe_directories,
            timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError):  # fmt: skip
        return None
    if completed.returncode != 0:
        if check_ownership:
            _raise_if_ownership_refused(
                completed.stderr or "",
                cwd=Path(str(start)) if start is not None else Path.cwd(),
            )
        return None
    top = completed.stdout.strip()
    if not top:
        return None
    try:
        return Path(top).resolve()
    except OSError:
        return None


def _attribute_root(cwd: Path) -> Path | None:
    """Return the nearest working-tree root containing *cwd*, without spawning git."""
    try:
        start = cwd.resolve()
    except OSError:
        start = cwd
    if not start.is_dir():
        start = start.parent
    for candidate in (start, *start.parents):
        if (candidate / ".git").exists():
            return candidate
    return None


def _configured_filter_drivers(root: Path) -> list[str]:
    """Return filter driver names configured in the repository and worktree scopes.

    The hardened environment drops system and global config. Git still reads the
    repository's local config and, when ``extensions.worktreeConfig`` is true,
    the worktree config; both scopes are queried with includes. A read failure
    other than "no matching keys" fails closed as a configuration error.
    """
    drivers: list[str] = []
    scopes = ["local"]
    extension = _hardened_run_bytes(
        ["config", "--local", "--includes", "--type=bool", "--get", "extensions.worktreeConfig"],
        cwd=root,
    )
    if extension.returncode not in {0, 1}:
        detail = extension.stderr.decode("utf-8", "replace").strip()
        raise ConfigurationError(f"could not read git filter config in {root}: {detail}")
    if extension.returncode == 0 and extension.stdout.strip().lower() == b"true":
        scopes.append("worktree")
    for scope in scopes:
        configured = _hardened_run_bytes(
            [
                "config",
                f"--{scope}",
                "--includes",
                "--name-only",
                "--get-regexp",
                r"^filter\.",
            ],
            cwd=root,
        )
        if configured.returncode not in {0, 1}:
            detail = configured.stderr.decode("utf-8", "replace").strip()
            label = "filter config" if scope == "local" else "worktree filter config"
            raise ConfigurationError(f"could not read git {label} in {root}: {detail}")
        if configured.returncode == 1:
            continue
        for raw in configured.stdout.splitlines():
            key = raw.decode("utf-8", "surrogateescape").strip()
            match = _FILTER_CONFIG_KEY_RE.match(key)
            if match is None:
                continue
            name = match.group(1)
            if name and name not in drivers:
                drivers.append(name)
    return drivers


def _filter_disable_config_pairs(cwd: Path) -> tuple[tuple[str, str], ...]:
    """Return config pairs that make every attribute-selected filter driver inert.

    Driver names are arbitrary git attribute values (``foo=bar`` and the
    reserved words ``set``, ``unset`` and ``unspecified`` included), so the
    pairs go through ``GIT_CONFIG_COUNT`` rather than ``-c`` where an ``=``
    would split the key. A failed discovery fails closed. Drivers configured in
    the repository's local or worktree config are included too, so a checkout or
    worktree command cannot run a filter whose attribute lives in another
    revision.
    """
    root = _attribute_root(cwd)
    if root is None:
        return ()
    drivers: list[str] = _configured_filter_drivers(root)
    listed = _hardened_run_bytes(
        ["ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=root,
    )
    if listed.returncode != 0:
        detail = listed.stderr.decode("utf-8", "replace").strip()
        raise ConfigurationError(f"could not list paths to check git filters in {root}: {detail}")
    raw_paths = listed.stdout
    if raw_paths:
        checked = _hardened_run_bytes(
            ["check-attr", "-z", "filter", "--stdin"],
            cwd=root,
            input_bytes=raw_paths,
        )
        if checked.returncode != 0:
            detail = checked.stderr.decode("utf-8", "replace").strip()
            raise ConfigurationError(f"could not read git attributes in {root}: {detail}")
        fields = checked.stdout.split(b"\0")
        for index in range(0, len(fields) - 2, 3):
            value = fields[index + 2]
            if not value:
                continue
            driver = value.decode("utf-8", "surrogateescape")
            if driver not in drivers:
                drivers.append(driver)
    pairs: list[tuple[str, str]] = []
    for name in drivers:
        pairs.extend(
            (
                (f"filter.{name}.clean", ""),
                (f"filter.{name}.smudge", ""),
                (f"filter.{name}.process", ""),
                (f"filter.{name}.required", "false"),
            )
        )
    return tuple(pairs)


def _effective_filter_cwd(args: Sequence[str], cwd: Path) -> Path:
    """Return the directory a leading ``-C``/``--git-dir``/``--work-tree`` selects."""
    current = cwd
    git_dir: Path | None = None
    work_tree: Path | None = None

    def _resolve(raw: str) -> Path:
        path = Path(raw)
        return path if path.is_absolute() else current / path

    index = 0
    while index < len(args):
        token = args[index]
        if token == "--":
            break
        if token == "-C":
            if index + 1 >= len(args):
                break
            current = _resolve(args[index + 1]).resolve()
            index += 2
            continue
        if token.startswith("-C") and len(token) > 2:
            current = _resolve(token[2:]).resolve()
            index += 1
            continue
        if token in {"--git-dir", "--work-tree"}:
            if index + 1 >= len(args):
                break
            value = _resolve(args[index + 1])
            if token == "--git-dir":
                git_dir = value
            else:
                work_tree = value
            index += 2
            continue
        if token.startswith("--git-dir="):
            git_dir = _resolve(token.split("=", 1)[1])
            index += 1
            continue
        if token.startswith("--work-tree="):
            work_tree = _resolve(token.split("=", 1)[1])
            index += 1
            continue
        if token in {"-c", "--config-env", "--namespace"}:
            index += 2
            continue
        if token.startswith("-"):
            index += 1
            continue
        break
    if work_tree is not None:
        return work_tree
    if git_dir is not None:
        return git_dir.parent if git_dir.name == ".git" else git_dir
    return current


def _config_pairs_for(args: Sequence[str], *, cwd: Path) -> tuple[tuple[str, str], ...]:
    sub_index = _skip_global_opts(args, 0)
    subcommand = args[sub_index] if sub_index < len(args) else ""
    if subcommand not in _FILTER_SENSITIVE_SUBCOMMANDS:
        return ()
    return _filter_disable_config_pairs(_effective_filter_cwd(args, cwd))


def offline_filter_config_pairs(args: Sequence[str], *, cwd: Path) -> tuple[tuple[str, str], ...]:
    """Return filter-neutralizing config pairs for one filter-sensitive git command."""
    return _config_pairs_for(args, cwd=cwd)


def run_offline_git(
    args: Sequence[str],
    *,
    cwd: Path,
    timeout_s: float | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run one offline-path git command on the hardened tier with filters inert."""
    return _hardened_run_text(
        args,
        cwd=cwd,
        timeout_s=timeout_s,
        config_pairs=_config_pairs_for(args, cwd=cwd),
    )


def run_offline_git_bytes(
    args: Sequence[str],
    *,
    cwd: Path,
    timeout_s: float | None = None,
) -> subprocess.CompletedProcess[bytes]:
    """Run one offline-path git command as bytes with the same fixed configuration."""
    return _hardened_run_bytes(
        args,
        cwd=cwd,
        timeout_s=timeout_s,
        config_pairs=_config_pairs_for(args, cwd=cwd),
    )


def git_global_config_argv(args: Sequence[str]) -> list[str]:
    """Return ``git config`` argv for global writes (no repo-local safe pins)."""
    return ["git", "config", *args]


__all__ = [
    "GIT_DIFF_OUTPUT_CONFIG",
    "GIT_HARDENED_CONFIG",
    "GIT_HARDENED_ENV",
    "GIT_SAFE_CONFIG",
    "absolute_git_dir",
    "git_argv",
    "git_authenticated_argv",
    "git_global_config_argv",
    "git_remote_identity_urls",
    "hardened_git_command",
    "hardened_git_env",
    "hardened_repo_toplevel",
    "local_review_git_enabled",
    "local_review_git_scope",
    "normalize_git_remote_url",
    "offline_filter_config_pairs",
    "read_remote_origin_url",
    "run_hardened_git",
    "run_offline_git",
    "run_offline_git_bytes",
    "url_rewrite_guard_config",
]
