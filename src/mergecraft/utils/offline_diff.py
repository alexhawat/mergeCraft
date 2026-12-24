"""Resolve a local unified diff for offline ``mergecraft diff-review``."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

from loguru import logger

from mergecraft.diff import diff_lines
from mergecraft.utils.credential_files import is_credential_file
from mergecraft.utils.git_hardening import git_argv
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


def _run_git(
    args: list[str],
    *,
    cwd: Path,
    timeout_s: float | None = None,
) -> subprocess.CompletedProcess[str]:
    if timeout_s is None:
        from mergecraft.utils.run_bounds import timeout_for_external_operation

        timeout_s = timeout_for_external_operation("git_diff")
    return subprocess.run(
        git_argv(args),
        cwd=cwd,
        check=False,
        capture_output=True,
        text=True,
        timeout=timeout_s,
    )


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


def git_merge_base_diff(
    *,
    cwd: Path,
    base: str,
    git_dir: Path | None = None,
) -> str:
    """Return unified diff of working tree + commits since merge-base with ``base``.

    Uses ``git diff --merge-base <base>`` so uncommitted edits are included and
    base-branch noise is excluded (same form mergecraft-reviewer expects).
    """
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
    return result.stdout


def git_ref_diff(
    *,
    cwd: Path,
    base: str,
    head: str,
    git_dir: Path | None = None,
) -> str:
    """Return unified diff between ``base`` and ``head``."""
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
    return result.stdout


def git_staged_diff(*, cwd: Path) -> str:
    """Return staged diff via ``git diff --cached``."""
    result = _run_git(["diff", "--cached"], cwd=cwd)
    if result.returncode != 0:
        msg = f"failed to compute staged diff: {result.stderr.strip()}"
        raise RuntimeError(msg)
    return result.stdout


def _nul_paths(data: str) -> list[str]:
    """Split a NUL-delimited ``git ls-files -z`` listing into paths."""
    return [item for item in data.split("\0") if item]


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
    listing = _run_git(["ls-files", "--others", "--exclude-standard", "-z"], cwd=cwd)
    patches: list[str] = []
    limitations: list[str] = []
    if listing.returncode == 0:
        for rel in _nul_paths(listing.stdout):
            # Runtime output must not become input to the next review. Tracked
            # paths at these locations still arrive through the ordinary diff.
            if is_untracked_runtime_artifact(rel) or rel in skip:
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
    untracked_text, limitations = _discover_untracked_additions(cwd)
    return result.stdout + untracked_text, limitations


def _git_names(args: list[str], *, cwd: Path, what: str) -> set[str]:
    """Return the NUL-separated path list of one ``git diff --name-only -z`` call."""
    result = _run_git(["diff", "--no-renames", "--name-only", "-z", *args], cwd=cwd)
    if result.returncode != 0:
        msg = f"failed to list {what} paths: {result.stderr.strip()}"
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
    head = _run_git(["rev-parse", "--verify", "--quiet", "HEAD^{commit}"], cwd=cwd)
    if head.returncode == 0:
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
    # A path the index deletes can reappear untracked (a rename put back);
    # its staged patch already stands for it.
    untracked_text, limitations = _discover_untracked_additions(cwd, skip=frozenset(from_index))
    return text + untracked_text, limitations


def git_range_diff(*, cwd: Path, range_spec: str) -> str:
    """Return unified diff for an explicit ``left..right`` range."""
    refuse_option_like_revision(range_spec, option="--range")
    for part in _split_range_parts(range_spec):
        if not _revision_exists(cwd, part):
            raise ValueError(f"unknown range revision {part!r}")
    result = _run_git(["diff", "--end-of-options", range_spec], cwd=cwd)
    if result.returncode != 0:
        msg = f"failed to compute diff for range {range_spec!r}: {result.stderr.strip()}"
        raise RuntimeError(msg)
    return result.stdout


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
        text = git_merge_base_diff(cwd=cwd, base=base_ref, git_dir=git_dir)
        # ``--merge-base`` never lists untracked files by construction, so a new
        # source file would otherwise be invisible to the default review (N7/D11).
        if text and not text.endswith("\n"):
            text = f"{text}\n"
        untracked_text, coverage_limitations = _discover_untracked_additions(cwd)
        text += untracked_text

    # Normalize trailing newline for stable line counts.
    if text and not text.endswith("\n"):
        text = f"{text}\n"
    path.write_text(text, encoding="utf-8")
    line_count = 0 if not text.strip() else text.count("\n")
    empty = not text.strip()
    logger.info(
        "» offline diff ready ({} lines{}{}) → {}",
        line_count,
        f", base={base_ref}" if base_ref else "",
        f", {len(coverage_limitations)} coverage limitation(s)" if coverage_limitations else "",
        path,
    )
    return DiffMaterialization(
        path=path,
        base_ref=base_ref,
        line_count=line_count,
        empty=empty,
        coverage_limitations=coverage_limitations,
    )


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
    "git_merge_base_diff",
    "git_range_diff",
    "git_ref_diff",
    "git_staged_diff",
    "git_uncommitted_diff_with_limitations",
    "git_unstaged_diff",
    "git_unstaged_diff_with_limitations",
    "materialize_diff",
    "refuse_non_diff_text",
    "refuse_option_like_revision",
    "summarize_diff",
]
