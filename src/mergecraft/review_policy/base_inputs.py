"""The operator's own review inputs, read from the run's source of truth.

``.mergecraft/learnings.md``, ``xrepo-learnings.md``, ``xrepo-brief.md``,
``memory.json`` and ``feedback.json`` steer every review. On a pull-request event
the pull request's own copies must never steer that same review, so these inputs are
read from the base commit through the contents API — the same pinning the analyzer
settings already use. An operator-owned ``pull_request_target`` run reads the
run-start tree (the base checkout), and a run with no pull request at all reads its
own workspace.

Every read fails toward reviewing more: a missing file is an empty input, and an
unreadable or oversized one is an empty input with a reason. The five texts are
written under ``dest/.mergecraft/`` so the run's consumers share one resolved copy.

Module: mergecraft.review_policy.base_inputs
Depends: mergecraft.scm.run_data

Exports:
    OPERATOR_INPUT_FILES: The five repository-relative names under ``.mergecraft/``.
    MAX_OPERATOR_INPUT_BYTES: The per-file size cap.
    BaseFile: One resolved input: its text, whether it was present, and a reason.
    OperatorInputs: The five resolved inputs, where they came from, and their root.
    read_base_file: Read one file from the base commit, cached for the run.
    resolve_operator_inputs: Resolve the five inputs for this run and write them.
"""

from __future__ import annotations

import base64
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any, Literal

from loguru import logger

if TYPE_CHECKING:
    from pathlib import Path

    from mergecraft.scm.protocol import ScmProvider

BaseFileStatus = Literal["present", "absent", "unreadable"]
OperatorInputSource = Literal["base_sha", "base_snapshot", "run_start_snapshot", "unavailable"]

#: The five files an operator owns under ``.mergecraft/`` and a pull request must not
#: steer its own review with. Same class, same rule, one resolver.
OPERATOR_INPUT_FILES: tuple[str, ...] = (
    "learnings.md",
    "xrepo-learnings.md",
    "xrepo-brief.md",
    "memory.json",
    "feedback.json",
)
#: 1 MiB per file: a review input larger than this is not an input.
MAX_OPERATOR_INPUT_BYTES: int = 1024 * 1024

_OPERATOR_INPUT_DIR = ".mergecraft"
_CAPPED_LEARNINGS_INPUTS = frozenset({"learnings.md", "xrepo-learnings.md"})


@dataclass(frozen=True, slots=True)
class BaseFile:
    """One resolved operator input.

    ``status`` is ``present`` (``text`` is the file), ``absent`` (the source has no
    such file, ``text`` is empty) or ``unreadable`` (the source has it but it cannot
    be used — oversized, not a regular file, undecodable — ``text`` is empty and
    ``detail`` says why).
    """

    text: str
    status: BaseFileStatus
    detail: str | None = None


@dataclass(frozen=True, slots=True)
class OperatorInputs:
    """The run's resolved operator inputs and where they came from."""

    root: Path
    source: OperatorInputSource
    files: Mapping[str, BaseFile]
    detail: str | None = None

    def text(self, name: str) -> str:
        """Return one input's text; an unknown or unresolved name is empty.

        Learnings inputs carry the same line-boundary cap and warning as the CLI
        path, whichever source the resolver read them from.
        """
        resolved = self.files.get(name)
        if resolved is None:
            return ""
        if name in _CAPPED_LEARNINGS_INPUTS:
            from mergecraft.utils.learnings import cap_learnings_text

            return cap_learnings_text(resolved.text, path=self.root / _OPERATOR_INPUT_DIR / name)
        return resolved.text


def _empty_inputs(
    root: Path, source: OperatorInputSource, detail: str | None = None
) -> OperatorInputs:
    files = {
        name: BaseFile("", "absent", detail or f"no {name} was resolved for this run")
        for name in OPERATOR_INPUT_FILES
    }
    return OperatorInputs(root=root, source=source, files=files, detail=detail)


def _http_status(err: BaseException) -> int | None:
    response = getattr(err, "response", None)
    status = getattr(response, "status_code", None)
    return status if isinstance(status, int) else None


def _file_from_payload(payload: Any, *, rel_path: str, max_bytes: int) -> BaseFile:
    if not isinstance(payload, dict) or payload.get("type") != "file":
        return BaseFile("", "unreadable", f"{rel_path} at the base is not a regular file")
    if payload.get("encoding") != "base64":
        return BaseFile("", "unreadable", f"{rel_path} at the base has no inline content")
    try:
        raw = base64.b64decode(str(payload.get("content") or ""))
    except Exception as err:  # a malformed base file is empty, never a crash
        return BaseFile("", "unreadable", f"{rel_path} at the base is invalid ({err})")
    if len(raw) > max_bytes:
        return BaseFile(
            "",
            "unreadable",
            f"{rel_path} at the base is too large ({len(raw)} bytes > {max_bytes})",
        )
    return BaseFile(raw.decode("utf-8", errors="replace"), "present", None)


async def _read_base_file_uncached(
    scm: ScmProvider,
    owner: str,
    repo: str,
    base_sha: str,
    rel_path: str,
    *,
    max_bytes: int,
) -> BaseFile:
    try:
        payload = await scm.get(
            f"/repos/{owner}/{repo}/contents/{rel_path}", params={"ref": base_sha}
        )
    except Exception as err:  # a base we cannot read is empty, never the head copy
        if _http_status(err) == 404:
            return BaseFile("", "absent", f"the PR base has no {rel_path}")
        return BaseFile(
            "", "unreadable", f"{rel_path} at the base could not be read ({type(err).__name__})"
        )
    return _file_from_payload(payload, rel_path=rel_path, max_bytes=max_bytes)


async def read_base_file(
    scm: ScmProvider,
    owner: str,
    repo: str,
    base_sha: str,
    rel_path: str,
    *,
    max_bytes: int = MAX_OPERATOR_INPUT_BYTES,
) -> BaseFile:
    """Read one ``.mergecraft/`` file from the base commit, once per run.

    Args:
        scm: Provider whose contents API serves the base commit.
        owner: Repository owner.
        repo: Repository name.
        base_sha: The pull request's base commit.
        rel_path: Repository-relative path of the file.
        max_bytes: Per-file cap; a larger file is ``unreadable``.

    Returns:
        The resolved input. A missing file is ``absent``; a file that cannot be used
        (not a regular file, not base64, oversized, unreadable) is ``unreadable``
        with a reason, and both carry empty text.
    """
    from mergecraft.scm.run_data import read_run_data

    return await read_run_data(
        scm,
        ("base-file", owner, repo, base_sha, rel_path),
        lambda: _read_base_file_uncached(scm, owner, repo, base_sha, rel_path, max_bytes=max_bytes),
    )


def _read_run_start_file(run_start_root: Path, name: str, *, max_bytes: int) -> BaseFile:
    path = run_start_root / _OPERATOR_INPUT_DIR / name
    rel_path = f"{_OPERATOR_INPUT_DIR}/{name}"
    if not path.is_file():
        return BaseFile("", "absent", f"the run-start tree has no {rel_path}")
    try:
        raw = path.read_bytes()
    except OSError as err:
        return BaseFile("", "unreadable", f"{rel_path} could not be read ({err})")
    if len(raw) > max_bytes:
        return BaseFile(
            "",
            "unreadable",
            f"{rel_path} is too large ({len(raw)} bytes > {max_bytes})",
        )
    return BaseFile(raw.decode("utf-8", errors="replace"), "present", None)


def event_base_sha(event: Mapping[str, Any] | None) -> str:
    """Return the bound event's ``pull_request.base.sha``, or ``""`` when absent.

    One reader for the event's base sha: the review-ignore resolver applies the same
    source rule as the operator-input resolver, so both read the boundary here.
    """
    pull = event.get("pull_request") if isinstance(event, Mapping) else None
    base = pull.get("base") if isinstance(pull, Mapping) else None
    sha = base.get("sha") if isinstance(base, Mapping) else None
    return sha.strip() if isinstance(sha, str) else ""


def _write_inputs(dest: Path, files: Mapping[str, BaseFile]) -> None:
    from mergecraft.utils.learnings import MAX_LEARNINGS_LENGTH, truncate_at_line_boundary

    target = dest / _OPERATOR_INPUT_DIR
    target.mkdir(parents=True, exist_ok=True)
    for name, resolved in files.items():
        text = resolved.text
        if name in _CAPPED_LEARNINGS_INPUTS:
            text = truncate_at_line_boundary(text, MAX_LEARNINGS_LENGTH)
        (target / name).write_text(text, encoding="utf-8")


async def resolve_operator_inputs(
    scm: ScmProvider,
    owner: str,
    repo: str,
    *,
    event: Mapping[str, Any] | None,
    operator_owned: bool,
    run_start_root: Path,
    dest: Path,
) -> OperatorInputs:
    """Resolve the five operator inputs for this run and write them under ``dest``.

    The source rule is the one ``resolve_review_ignore`` already uses: an
    operator-owned run or a run with no pull request reads the run-start tree; a
    pull request reads its base commit; a pull request without a base sha reads
    nothing (never its own copy).

    Args:
        scm: Provider used to read a pull request's base commit.
        owner: Repository owner.
        repo: Repository name.
        event: The bound GitHub event.
        operator_owned: Whether the run-start tree already is the base
            (``pull_request_target``).
        run_start_root: The tree the run started from.
        dest: Directory the resolved texts are written under, in ``.mergecraft/``.

    Returns:
        The five resolved inputs, the source they came from, and their root.
    """
    pull = event.get("pull_request") if isinstance(event, Mapping) else None
    source: OperatorInputSource
    detail: str | None = None
    files: dict[str, BaseFile]
    if operator_owned:
        source = "base_snapshot"
        files = {
            name: _read_run_start_file(run_start_root, name, max_bytes=MAX_OPERATOR_INPUT_BYTES)
            for name in OPERATOR_INPUT_FILES
        }
    elif not isinstance(pull, Mapping):
        source = "run_start_snapshot"
        files = {
            name: _read_run_start_file(run_start_root, name, max_bytes=MAX_OPERATOR_INPUT_BYTES)
            for name in OPERATOR_INPUT_FILES
        }
    else:
        from mergecraft.review_policy.ignore_paths import _event_base_sha

        base_sha = _event_base_sha(event)
        if not base_sha:
            source = "unavailable"
            detail = "the PR base commit is unknown"
            logger.warning("operator inputs: {} — reading none of them", detail)
            inputs = _empty_inputs(dest, source, detail)
            _write_inputs(dest, inputs.files)
            return inputs
        source = "base_sha"
        files = {
            name: await read_base_file(scm, owner, repo, base_sha, f"{_OPERATOR_INPUT_DIR}/{name}")
            for name in OPERATOR_INPUT_FILES
        }
    inputs = OperatorInputs(root=dest, source=source, files=files, detail=detail)
    _write_inputs(dest, inputs.files)
    for name, resolved in inputs.files.items():
        if resolved.status == "unreadable":
            logger.warning(
                "operator inputs: {} is unusable — {}; continuing with an empty copy",
                PurePosixPath(_OPERATOR_INPUT_DIR) / name,
                resolved.detail,
            )
    return inputs


__all__ = [
    "MAX_OPERATOR_INPUT_BYTES",
    "OPERATOR_INPUT_FILES",
    "BaseFile",
    "BaseFileStatus",
    "OperatorInputSource",
    "OperatorInputs",
    "event_base_sha",
    "read_base_file",
    "resolve_operator_inputs",
]
