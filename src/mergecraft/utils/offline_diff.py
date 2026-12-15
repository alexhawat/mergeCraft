"""Resolve a local unified diff for offline ``mergecraft diff-review``."""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

from loguru import logger

from mergecraft.diff import DiffFile, diff_lines, parse_diff
from mergecraft.diff.quoting import unquote_git_path_bytes
from mergecraft.errors import ConfigurationError
from mergecraft.utils.credential_files import is_credential_file
from mergecraft.utils.git_hardening import hardened_git_command
from mergecraft.utils.runtime_artifacts import is_untracked_runtime_artifact

_DEFAULT_BASES = ("main", "master", "develop", "trunk")
_MAX_UNTRACKED_FILE_BYTES = 256 * 1024


@dataclass(slots=True)
class DiffMaterialization:
    """Result of writing a reviewable unified diff to disk."""

    path: Path
    base_ref: str | None
    line_count: int
    empty: bool
    #: Working-tree paths the default materialization deliberately left out
    #: (oversized, binary, symlink, non-UTF-8). Carried on the
    #: result so an empty diff can never silently read as "nothing to review"
    #: (D11/D12) — the exclusion is visible, not just a log line.
    coverage_limitations: tuple[str, ...] = ()


_FILTER_SENSITIVE_SUBCOMMANDS = frozenset({"diff", "status"})


def _git_timeout(timeout_s: float | None) -> float:
    if timeout_s is not None:
        return timeout_s
    from mergecraft.utils.run_bounds import timeout_for_external_operation

    return timeout_for_external_operation("git_diff")


def _ownership_refusal(stderr: str, *, cwd: Path) -> ConfigurationError:
    """Return the configuration error for git's dubious-ownership refusal."""
    return ConfigurationError(
        f"local review refused {cwd}: {stderr.strip()}\n"
        "the fixed git environment does not read global safe.directory entries; "
        "review a checkout owned by the current user"
    )


def _check_ownership(stderr: str, *, cwd: Path) -> None:
    lowered = stderr.lower()
    if "dubious ownership" in lowered or "safe.directory" in lowered:
        raise _ownership_refusal(stderr, cwd=cwd)


def _hardened_argv_env(
    args: list[str],
    *,
    config_pairs: tuple[tuple[str, str], ...] = (),
) -> tuple[list[str], dict[str, str]]:
    argv, env = hardened_git_command(args)
    if not config_pairs:
        return argv, env
    child_env = dict(env)
    child_env["GIT_CONFIG_COUNT"] = str(len(config_pairs))
    for index, (key, value) in enumerate(config_pairs):
        child_env[f"GIT_CONFIG_KEY_{index}"] = key
        child_env[f"GIT_CONFIG_VALUE_{index}"] = value
    return argv, child_env


def _run_hardened_text(
    args: list[str],
    *,
    cwd: Path,
    timeout_s: float | None = None,
    config_pairs: tuple[tuple[str, str], ...] = (),
) -> subprocess.CompletedProcess[str]:
    argv, env = _hardened_argv_env(args, config_pairs=config_pairs)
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
        _check_ownership(result.stderr or "", cwd=cwd)
    return result


def _run_hardened_bytes(
    args: list[str],
    *,
    cwd: Path,
    timeout_s: float | None = None,
    input_bytes: bytes | None = None,
    config_pairs: tuple[tuple[str, str], ...] = (),
) -> subprocess.CompletedProcess[bytes]:
    argv, env = _hardened_argv_env(args, config_pairs=config_pairs)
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
        _check_ownership((result.stderr or b"").decode("utf-8", "replace"), cwd=cwd)
    return result


def _subcommand(args: list[str]) -> str:
    """Return the git subcommand token, skipping leading global options."""
    index = 0
    while index < len(args):
        token = args[index]
        if token in {"-C", "--git-dir", "--work-tree", "--namespace"}:
            index += 2
            continue
        if token.startswith("-"):
            index += 1
            continue
        return token
    return ""


def _filter_disable_pairs(*, cwd: Path) -> tuple[tuple[str, str], ...]:
    """Return command-scope config pairs that make every attribute filter inert.

    Driver names are arbitrary git attribute values (``foo=bar`` and the
    reserved words ``set``, ``unset`` and ``unspecified`` included), so the
    pairs go through ``GIT_CONFIG_COUNT`` rather than ``-c`` where an ``=``
    would split the key. A failed discovery fails closed.
    """
    listed = _run_hardened_bytes(
        ["ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=cwd,
    )
    if listed.returncode != 0:
        msg = f"could not list paths to check git filters in {cwd}: {listed.stderr.decode('utf-8', 'replace').strip()}"
        raise ConfigurationError(msg)
    raw_paths = listed.stdout
    if not raw_paths:
        return ()
    checked = _run_hardened_bytes(
        ["check-attr", "-z", "filter", "--stdin"],
        cwd=cwd,
        input_bytes=raw_paths,
    )
    if checked.returncode != 0:
        msg = f"could not read git attributes in {cwd}: {checked.stderr.decode('utf-8', 'replace').strip()}"
        raise ConfigurationError(msg)
    fields = checked.stdout.split(b"\0")
    drivers: list[str] = []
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


def _config_pairs_for(args: list[str], *, cwd: Path) -> tuple[tuple[str, str], ...]:
    if _subcommand(args) not in _FILTER_SENSITIVE_SUBCOMMANDS:
        return ()
    return _filter_disable_pairs(cwd=cwd)


def run_offline_git(
    args: list[str],
    *,
    cwd: Path,
    timeout_s: float | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run one offline-path git command on the hardened tier with filters inert."""
    return _run_hardened_text(
        args,
        cwd=cwd,
        timeout_s=timeout_s,
        config_pairs=_config_pairs_for(args, cwd=cwd),
    )


def run_offline_git_bytes(
    args: list[str],
    *,
    cwd: Path,
    timeout_s: float | None = None,
) -> subprocess.CompletedProcess[bytes]:
    """Run one offline-path git command as bytes with the same fixed configuration."""
    return _run_hardened_bytes(
        args,
        cwd=cwd,
        timeout_s=timeout_s,
        config_pairs=_config_pairs_for(args, cwd=cwd),
    )


def _run_git(
    args: list[str],
    *,
    cwd: Path,
    timeout_s: float | None = None,
) -> subprocess.CompletedProcess[str]:
    """Offline git seam used by the diff helpers (patchable in unit tests)."""
    return run_offline_git(args, cwd=cwd, timeout_s=timeout_s)


def detect_default_base(cwd: Path, *, git_dir: Path | None = None) -> str:
    """Pick a sensible merge-base ref for offline review."""
    _ = git_dir  # reserved for worktree callers; git discovers metadata from ``cwd``.
    # Prefer upstream of current branch when set.
    upstream = _run_git(
        ["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}"],
        cwd=cwd,
    )
    if upstream.returncode == 0:
        ref = upstream.stdout.strip()
        if ref:
            return ref

    for name in _DEFAULT_BASES:
        for candidate in (f"origin/{name}", name):
            probe = _run_git(["rev-parse", "--verify", candidate], cwd=cwd)
            if probe.returncode == 0:
                return candidate

    # Last resort: empty tree vs HEAD (shows all commits as adds) — prefer HEAD^ if exists.
    parent = _run_git(["rev-parse", "--verify", "HEAD^"], cwd=cwd)
    if parent.returncode == 0:
        return "HEAD^"
    msg = (
        "could not detect a base branch (tried upstream, origin/main|master|develop, HEAD^). "
        "pass --base explicitly."
    )
    raise RuntimeError(msg)


def _split_range_parts(value: str) -> tuple[str, ...]:
    """Split a ``left..right`` / ``left...right`` range into its two sides."""
    for separator in ("...", ".."):
        if separator in value:
            return tuple(value.split(separator, 1))
    return (value,)


def _refuse_one_revision(value: str, *, option: str) -> None:
    if not value or "\0" in value or "\n" in value:
        msg = f"{option} must not be empty or contain a NUL or newline: {value!r}"
        raise ValueError(msg)
    if value.startswith("-"):
        msg = f"{option} must not start with '-': {value!r}"
        raise ValueError(msg)
    if value.startswith("origin/"):
        branch = value.removeprefix("origin/")
        if branch.startswith(("-", "+")) or ":" in branch:
            msg = f"{option} must not name an option-like branch: {value!r}"
            raise ValueError(msg)


def refuse_option_like_revision(value: str, *, option: str) -> None:
    """Refuse a revision git could read as an option (D7).

    A value that starts with ``-`` reaches git as an option: ``--base`` was
    shown to truncate a file through ``--output=…``, and a fetch refspec to run
    a command through ``--upload-pack=…``. Values are checked before any git
    process starts. An ``origin/`` prefix is inspected as well, because the
    branch part becomes a refspec positional.

    Args:
        value (str): The operator-supplied revision.
        option (str): The CLI option that carried it (``--base``, ``--head``,
            ``--range``). For ``--range`` both sides of ``..``/``...`` are
            checked.

    Raises:
        ValueError: When the value is empty, contains a NUL or newline, starts
            with ``-``, or names an option-like ``origin/`` branch.
    """
    if option == "--range":
        for part in _split_range_parts(value):
            _refuse_one_revision(part, option=option)
        return
    _refuse_one_revision(value, option=option)


def _revision_exists(cwd: Path, revision: str) -> bool:
    """Return whether *revision* resolves to a commit (D10)."""
    probe = _run_git(
        ["rev-parse", "--verify", "--quiet", "--end-of-options", f"{revision}^{{commit}}"],
        cwd=cwd,
    )
    return probe.returncode == 0


def _commit_of(cwd: Path, revision: str) -> str | None:
    """Return the commit id *revision* names, or ``None`` when it names none."""
    probe = _run_git(
        ["rev-parse", "--verify", "--quiet", "--end-of-options", f"{revision}^{{commit}}"],
        cwd=cwd,
    )
    return probe.stdout.strip() or None if probe.returncode == 0 else None


def _merge_base_of(cwd: Path, left: str, right: str) -> str | None:
    """Return the merge base of two revisions, or ``None`` when git finds none."""
    probe = _run_git(["merge-base", "--end-of-options", left, right], cwd=cwd)
    return probe.stdout.strip() or None if probe.returncode == 0 else None


def _present_at(cwd: Path, commit: str | None, rel: str) -> bool:
    """Return whether the tree of *commit* has *rel*; no commit has nothing."""
    if commit is None:
        return False
    probe = _run_git(["cat-file", "-e", "--end-of-options", f"{commit}:{rel}"], cwd=cwd)
    return probe.returncode == 0


def withhold_new_credential_files(
    text: str, *, cwd: Path, base_commit: str | None
) -> tuple[str, tuple[str, ...]]:
    """Drop every credential file the diff adds relative to *base_commit*.

    A credential-named file (:func:`~mergecraft.utils.credential_files.is_credential_file`)
    whose post-image path is absent from the comparison base is new to this
    change: staged, committed on the branch under review, or edited after being
    staged. Its whole section leaves the diff and the path is reported as a
    coverage limitation. A credential-named file that the base already has is
    left in: it is in history already, and the secret analyzers judge it.
    A section whose file cannot be named (its path is not UTF-8, so the name
    rules cannot be applied) is withheld as well; a deletion is kept.

    Args:
        text (str): The unified diff git produced.
        cwd (Path): Repository the diff was taken in.
        base_commit (str | None): The commit the diff compares against;
            ``None`` (an unborn branch, an unresolvable base) means every
            credential-named file is new.

    Returns:
        tuple[str, tuple[str, ...]]: The diff without those sections, and one
            ``credential file not reviewed: <path>`` or
            ``undecodable path not reviewed: <path>`` line per withheld path.
    """
    parsed = parse_diff(text)
    kept = [parsed.preamble]
    withheld: list[str] = []
    for section in parsed.files:
        if _path_unknown(section):
            withheld.append(_undecodable_section_notice(section))
            continue
        rel = section.new_path
        if (
            rel is not None
            and is_credential_file(rel, root=cwd)
            and not _present_at(cwd, base_commit, rel)
        ):
            withheld.append(f"credential file not reviewed: {rel}")
            continue
        kept.append(section.text)
    return "".join(kept), tuple(dict.fromkeys(withheld))


def _run_git_raw(args: list[str], *, cwd: Path) -> subprocess.CompletedProcess[bytes]:
    """Run git and keep its output as bytes (path listings need not be UTF-8)."""
    return _run_hardened_bytes(
        args,
        cwd=cwd,
        config_pairs=_config_pairs_for(args, cwd=cwd),
    )


def _undecodable_notice(raw: bytes) -> str:
    """Name a path whose bytes are not UTF-8 as left out of the review."""
    return f"undecodable path not reviewed: {raw.decode('utf-8', 'backslashreplace')}"


def _path_unknown(section: DiffFile) -> bool:
    """Return whether a section's file cannot be named (a deletion can be)."""
    if section.new_path is not None:
        return False
    return not (section.status == "deleted" and section.old_path is not None)


def _undecodable_section_notice(section: DiffFile) -> str:
    """Name a section whose path is not UTF-8, from its header's post-image token."""
    header = section.text.split("\n", 1)[0].rstrip("\r")
    body = header.removeprefix("diff --git ")
    start = body.rfind(' "')
    raw = unquote_git_path_bytes(body[start + 1 :]) if start >= 0 else None
    if raw is not None and raw.startswith(b"b/"):
        return _undecodable_notice(raw[2:])
    return f"undecodable path not reviewed: {body}"


def _head_commit(cwd: Path) -> str | None:
    """Return ``HEAD``'s commit, or ``None`` before the first commit."""
    return _commit_of(cwd, "HEAD")


def git_merge_base_diff(
    *,
    cwd: Path,
    base: str,
    git_dir: Path | None = None,
) -> str:
    """Return unified diff of working tree + commits since merge-base with ``base``.

    Uses ``git diff --merge-base <base>`` so uncommitted edits are included and
    base-branch noise is excluded (same form mergecraft-reviewer expects). New
    credential files are withheld (:func:`withhold_new_credential_files`).
    """
    text, _ = git_merge_base_diff_with_limitations(cwd=cwd, base=base, git_dir=git_dir)
    return text


def git_merge_base_diff_with_limitations(
    *,
    cwd: Path,
    base: str,
    git_dir: Path | None = None,
) -> tuple[str, tuple[str, ...]]:
    """Return :func:`git_merge_base_diff`'s text and the credential files it withheld."""
    _ = git_dir
    refuse_option_like_revision(base, option="--base")
    # Ensure base ref exists locally when it looks like origin/<name>.
    if base.startswith("origin/"):
        branch = base.removeprefix("origin/")
        fetch = _run_git(
            [
                "fetch",
                "--no-tags",
                "--depth",
                "200",
                "--end-of-options",
                "origin",
                f"{branch}:refs/remotes/origin/{branch}",
            ],
            cwd=cwd,
        )
        if fetch.returncode != 0:
            logger.warning("git fetch of {} failed (continuing): {}", base, fetch.stderr.strip())

    if not _revision_exists(cwd, base):
        raise ValueError(f"unknown base revision {base!r}")
    result = _run_git(["diff", "--merge-base", "--end-of-options", base], cwd=cwd)
    if result.returncode != 0:
        msg = f"failed to compute diff against {base!r}: {result.stderr.strip()}"
        raise RuntimeError(msg)
    return withhold_new_credential_files(
        result.stdout, cwd=cwd, base_commit=_merge_base_of(cwd, base, "HEAD")
    )


def git_ref_diff(
    *,
    cwd: Path,
    base: str,
    head: str,
    git_dir: Path | None = None,
) -> str:
    """Return unified diff between ``base`` and ``head``, new credential files withheld."""
    text, _ = git_ref_diff_with_limitations(cwd=cwd, base=base, head=head, git_dir=git_dir)
    return text


def git_ref_diff_with_limitations(
    *,
    cwd: Path,
    base: str,
    head: str,
    git_dir: Path | None = None,
) -> tuple[str, tuple[str, ...]]:
    """Return :func:`git_ref_diff`'s text and the credential files it withheld."""
    _ = git_dir
    refuse_option_like_revision(base, option="--base")
    refuse_option_like_revision(head, option="--head")
    resolved_base = base
    if not _revision_exists(cwd, base) and not base.startswith("origin/"):
        candidate = f"origin/{base}"
        if _revision_exists(cwd, candidate):
            resolved_base = candidate
    if not _revision_exists(cwd, resolved_base):
        raise ValueError(f"unknown base revision {base!r}")
    if not _revision_exists(cwd, head):
        raise ValueError(f"unknown head revision {head!r}")
    result = _run_git(["diff", "--end-of-options", f"{resolved_base}...{head}"], cwd=cwd)
    if result.returncode != 0:
        msg = (
            f"failed to compute diff {base!r}...{head!r}: {result.stderr.strip()}. "
            "Fetch sufficient shared history before retrying; endpoint comparison is not equivalent."
        )
        raise RuntimeError(msg)
    return withhold_new_credential_files(
        result.stdout, cwd=cwd, base_commit=_merge_base_of(cwd, resolved_base, head)
    )


def git_staged_diff(*, cwd: Path) -> str:
    """Return staged diff via ``git diff --cached``, new credential files withheld."""
    text, _ = git_staged_diff_with_limitations(cwd=cwd)
    return text


def git_staged_diff_with_limitations(*, cwd: Path) -> tuple[str, tuple[str, ...]]:
    """Return the staged diff and the credential files it withheld.

    A credential file staged for the first time is absent from ``HEAD`` and is
    withheld; a staged edit of a file ``HEAD`` already tracks is kept.
    """
    result = _run_git(["diff", "--cached"], cwd=cwd)
    if result.returncode != 0:
        msg = f"failed to compute staged diff: {result.stderr.strip()}"
        raise RuntimeError(msg)
    return withhold_new_credential_files(result.stdout, cwd=cwd, base_commit=_head_commit(cwd))


def _nul_paths(data: bytes) -> list[str]:
    """Split a NUL-delimited ``-z`` listing into paths.

    A name that is not UTF-8 keeps its bytes as surrogate escapes, so it can
    still be passed back to git and to the file system.
    """
    return [os.fsdecode(item) for item in data.split(b"\0") if item]


def _is_undecodable(rel: str) -> bool:
    """Return whether *rel* (from :func:`_nul_paths`) holds bytes that are not UTF-8."""
    try:
        rel.encode("utf-8")
    except UnicodeEncodeError:
        return True
    return False


def _discover_untracked_additions(
    cwd: Path, *, skip: frozenset[str] = frozenset()
) -> tuple[str, tuple[str, ...]]:
    """Return unified patches for eligible untracked files and their exclusions.

    This is the discovery half of :func:`git_unstaged_diff`, reused by the
    default ``--merge-base`` materialization (D11). A file that is skipped —
    credential file, symlink, oversized, binary, non-UTF-8 — is returned as a
    coverage limitation as well as logged. Gitignored untracked paths are outside the
    source scope, not omitted changes: their existence must not make an
    otherwise clean checkout incomplete. Tracked paths still enter via Git's
    diff even when an ignore pattern matches them. Paths in ``skip`` are
    already covered by the caller's patch and are left out.
    """
    listing = _run_git_raw(["ls-files", "--others", "--exclude-standard", "-z"], cwd=cwd)
    patches: list[str] = []
    limitations: list[str] = []
    if listing.returncode == 0:
        for rel in _nul_paths(listing.stdout):
            # Runtime output must not become input to the next review. Tracked
            # paths at these locations still arrive through the ordinary diff.
            if is_untracked_runtime_artifact(rel) or rel in skip:
                continue
            # A name that is not UTF-8 cannot be checked against the name rules
            # (nor written into a diff the review can read): fail closed.
            if _is_undecodable(rel):
                limitations.append(_undecodable_notice(os.fsencode(rel)))
                continue
            # Credential files are named as a coverage limitation and never
            # opened: their bytes must not reach the review input (D1/D2).
            if is_credential_file(rel, root=cwd):
                limitations.append(f"credential file not reviewed: {rel}")
                continue
            path = cwd / rel
            if path.is_symlink():
                limitations.append(f"symlink not reviewed: {rel}")
                continue
            if not path.is_file():
                continue
            try:
                raw = path.read_bytes()
            except OSError:
                limitations.append(f"unreadable file not reviewed: {rel}")
                continue
            if len(raw) > _MAX_UNTRACKED_FILE_BYTES:
                logger.info("skipped oversized untracked file in unstaged diff: {}", rel)
                limitations.append(f"oversized file not reviewed: {rel}")
                continue
            if b"\0" in raw:
                logger.info("skipped binary untracked file in unstaged diff: {}", rel)
                limitations.append(f"binary file not reviewed: {rel}")
                continue
            try:
                raw.decode("utf-8")
            except UnicodeDecodeError:
                logger.info("skipped non-UTF-8 untracked file in unstaged diff: {}", rel)
                limitations.append(f"non-UTF-8 file not reviewed: {rel}")
                continue
            patch = _run_git(["diff", "--no-index", "--", "/dev/null", rel], cwd=cwd)
            if patch.returncode not in (0, 1):
                msg = f"failed to compute untracked diff for {rel!r}: {patch.stderr.strip()}"
                raise RuntimeError(msg)
            patches.append(patch.stdout)
    return "".join(patches), tuple(limitations)


def git_unstaged_diff(*, cwd: Path) -> str:
    """Return unstaged working-tree diff (tracked edits plus untracked adds)."""
    text, _ = git_unstaged_diff_with_limitations(cwd=cwd)
    return text


def git_unstaged_diff_with_limitations(*, cwd: Path) -> tuple[str, tuple[str, ...]]:
    """Return the unstaged patch and eligible additions omitted from coverage."""
    result = _run_git(["diff"], cwd=cwd)
    if result.returncode != 0:
        msg = f"failed to compute unstaged diff: {result.stderr.strip()}"
        raise RuntimeError(msg)
    # The index is what ``git diff`` compares against, but a credential file
    # staged and then edited is still new relative to ``HEAD``.
    tracked_text, withheld = withhold_new_credential_files(
        result.stdout, cwd=cwd, base_commit=_head_commit(cwd)
    )
    untracked_text, limitations = _discover_untracked_additions(cwd)
    return tracked_text + untracked_text, withheld + limitations


def _git_names(args: list[str], *, cwd: Path, what: str) -> set[str]:
    """Return the NUL-separated path list of one ``git diff --name-only -z`` call."""
    result = _run_git_raw(["diff", "--no-renames", "--name-only", "-z", *args], cwd=cwd)
    if result.returncode != 0:
        msg = f"failed to list {what} paths: {os.fsdecode(result.stderr).strip()}"
        raise RuntimeError(msg)
    return set(_nul_paths(result.stdout))


def git_uncommitted_diff_with_limitations(*, cwd: Path) -> tuple[str, tuple[str, ...]]:
    """Return staged plus unstaged changes against ``HEAD``, with untracked adds.

    This is the union of ``--staged`` and ``--unstaged``, one patch per path:

    * a path whose work-tree file differs from ``HEAD`` and exists gets the
      ``HEAD``-to-work-tree patch (its newest content, staged edits included);
    * a path changed in the index (``HEAD``-to-index) whose work-tree file is
      missing, or matches ``HEAD`` again (restored, a mode-only change), or
      that the index deletes (also when the file is back in the work tree
      untracked, as after a rename put back), gets its staged patch: what a
      commit would record;
    * untracked files are added as for ``--unstaged``, except a path that
      already took its staged patch (deleted in the index, put back in the
      work tree).

    Rename detection is off, so a rename is a deletion plus an addition and
    every path is classified on its own. Before the first commit the empty
    tree stands in for ``HEAD``.
    """
    head_commit = _head_commit(cwd)
    if head_commit is not None:
        base = "HEAD"
    else:
        empty = _run_git(["hash-object", "-t", "tree", "/dev/null"], cwd=cwd)
        if empty.returncode != 0:
            msg = f"failed to resolve the empty tree: {empty.stderr.strip()}"
            raise RuntimeError(msg)
        base = empty.stdout.strip()
    staged = _git_names(["--cached", base], cwd=cwd, what="staged")
    deleted_in_index = _git_names(
        ["--cached", "--diff-filter=D", base], cwd=cwd, what="staged deletion"
    )
    in_work_tree = _git_names([base], cwd=cwd, what="changed")
    missing = {rel for rel in staged if not (cwd / rel).exists() and not (cwd / rel).is_symlink()}
    from_index = sorted((staged - in_work_tree) | missing | deleted_in_index)

    excluded = [f":(exclude,literal){rel}" for rel in from_index]
    result = _run_git(["diff", "--no-renames", base, "--", ".", *excluded], cwd=cwd)
    if result.returncode != 0:
        msg = f"failed to compute uncommitted diff: {result.stderr.strip()}"
        raise RuntimeError(msg)
    text = result.stdout
    if from_index:
        literal = [f":(literal){rel}" for rel in from_index]
        kept = _run_git(["diff", "--no-renames", "--cached", base, "--", *literal], cwd=cwd)
        if kept.returncode != 0:
            msg = f"failed to compute staged diff: {kept.stderr.strip()}"
            raise RuntimeError(msg)
        text += kept.stdout
    text, withheld = withhold_new_credential_files(text, cwd=cwd, base_commit=head_commit)
    # A path the index deletes can reappear untracked (a rename put back);
    # its staged patch already stands for it.
    untracked_text, limitations = _discover_untracked_additions(cwd, skip=frozenset(from_index))
    return text + untracked_text, withheld + limitations


def _range_base_commit(cwd: Path, range_spec: str) -> str | None:
    """Return the commit a range's diff compares against.

    ``left...right`` compares against their merge base; ``left..right`` and a
    single revision compare against ``left``.
    """
    if "..." in range_spec:
        left, right = range_spec.split("...", 1)
        return _merge_base_of(cwd, left, right)
    return _commit_of(cwd, _split_range_parts(range_spec)[0])


def git_range_diff(*, cwd: Path, range_spec: str) -> str:
    """Return unified diff for an explicit ``left..right`` range, credential files withheld."""
    text, _ = git_range_diff_with_limitations(cwd=cwd, range_spec=range_spec)
    return text


def git_range_diff_with_limitations(*, cwd: Path, range_spec: str) -> tuple[str, tuple[str, ...]]:
    """Return :func:`git_range_diff`'s text and the credential files it withheld."""
    refuse_option_like_revision(range_spec, option="--range")
    for part in _split_range_parts(range_spec):
        if not _revision_exists(cwd, part):
            raise ValueError(f"unknown range revision {part!r}")
    result = _run_git(["diff", "--end-of-options", range_spec], cwd=cwd)
    if result.returncode != 0:
        msg = f"failed to compute diff for range {range_spec!r}: {result.stderr.strip()}"
        raise RuntimeError(msg)
    return withhold_new_credential_files(
        result.stdout, cwd=cwd, base_commit=_range_base_commit(cwd, range_spec)
    )


def refuse_non_diff_text(text: str, *, source: str) -> None:
    """Raise ``ValueError`` when *text* is not a unified diff (D6).

    ``--diff`` takes an operator-supplied file. A file full of ANSI escapes
    (``git -c color.ui=always diff``) or an ordinary text file used to
    materialize as an empty review and pass. An empty or whitespace-only file
    keeps today's empty-diff behaviour, and plain ``diff -u`` output is accepted.

    Args:
        text (str): The file's text, already decoded.
        source (str): How to name the file in the error message (e.g. the
            ``--diff`` path).

    Raises:
        ValueError: When the text is coloured or has no diff header.
    """
    if "\x1b" in text:
        msg = f"{source} contains ANSI escape sequences; pass an uncoloured diff"
        raise ValueError(msg)
    if not text.strip():
        return
    lines = diff_lines(text, strip_cr=True)
    if any(line.startswith("diff --git ") for line in lines):
        return
    for index, line in enumerate(lines):
        if line.startswith("--- ") and any(
            later.startswith("+++ ") for later in lines[index + 1 :]
        ):
            return
    msg = (
        f"{source} is not a unified diff: no 'diff --git' header and no "
        "'--- ' line followed by a '+++ ' line"
    )
    raise ValueError(msg)


def materialize_diff(
    *,
    cwd: Path,
    out_dir: Path,
    base: str | None = None,
    diff_file: Path | None = None,
    git_dir: Path | None = None,
) -> DiffMaterialization:
    """Write the reviewable unified diff to ``out_dir/review.diff``."""
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "review.diff"
    base_ref: str | None = None
    coverage_limitations: tuple[str, ...] = ()

    if diff_file is not None:
        text = diff_file.read_text(encoding="utf-8")
        refuse_non_diff_text(text, source=f"--diff file {diff_file}")
        base_ref = None
    else:
        base_ref = base or detect_default_base(cwd, git_dir=git_dir)
        text, withheld = git_merge_base_diff_with_limitations(
            cwd=cwd, base=base_ref, git_dir=git_dir
        )
        # ``--merge-base`` never lists untracked files by construction, so a new
        # source file would otherwise be invisible to the default review (N7/D11).
        if text and not text.endswith("\n"):
            text = f"{text}\n"
        untracked_text, untracked_limitations = _discover_untracked_additions(cwd)
        text += untracked_text
        coverage_limitations = withheld + untracked_limitations

    # Normalize trailing newline for stable line counts.
    if text and not text.endswith("\n"):
        text = f"{text}\n"
    path.write_text(text, encoding="utf-8")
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


def display_diff_path(diff_path: str, *, invocation_root: Path) -> str:
    """Return the diff path relative to the invocation directory or home."""
    path = Path(diff_path)
    try:
        resolved = path.resolve()
    except OSError:
        resolved = path
    try:
        return resolved.relative_to(invocation_root.resolve()).as_posix()
    except ValueError:
        pass
    try:
        home = Path.home().resolve()
        return f"~/{resolved.relative_to(home).as_posix()}"
    except (ValueError, OSError, RuntimeError):
        return str(resolved)


def summarize_diff(text: str) -> str:
    """Return a short TOC-like summary of changed paths in a unified diff."""
    from mergecraft.utils.diff_paths import post_image_path_from_header

    paths: list[str] = []
    for line in diff_lines(text, strip_cr=True):
        if line.startswith("diff --git "):
            # diff --git a/foo b/foo (paths may contain spaces or be quoted)
            path = post_image_path_from_header(line)
            if path is not None:
                paths.append(path)
                continue
            parts = line.split()
            if len(parts) >= 4:
                paths.append(parts[3].removeprefix("b/"))
    if not paths:
        return "(empty diff)"
    listed = "\n".join(f"- {p}" for p in paths)
    return f"{len(paths)} file(s) changed:\n{listed}"


__all__ = [
    "DiffMaterialization",
    "detect_default_base",
    "display_diff_path",
    "git_merge_base_diff",
    "git_merge_base_diff_with_limitations",
    "git_range_diff",
    "git_range_diff_with_limitations",
    "git_ref_diff",
    "git_ref_diff_with_limitations",
    "git_staged_diff",
    "git_staged_diff_with_limitations",
    "git_uncommitted_diff_with_limitations",
    "git_unstaged_diff",
    "git_unstaged_diff_with_limitations",
    "materialize_diff",
    "refuse_non_diff_text",
    "refuse_option_like_revision",
    "run_offline_git",
    "run_offline_git_bytes",
    "summarize_diff",
    "withhold_new_credential_files",
]
