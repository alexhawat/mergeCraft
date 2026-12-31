"""Policy rules as a review applies them — load once, evaluate every changed path.

Review reads exactly two operator-owned documents, ``.mergecraft/policy/rules.yaml``
and ``.mergecraft/policy/exceptions.yaml``. Their presence is the opt-in: a
repository without ``rules.yaml`` evaluates no rules, and the shipped example
packs are never loaded here. The rules that judge a pull request come from a
source the pull request cannot write — the operator-owned settings snapshot a
``pull_request_target`` run captured before checkout, or the pull request's base
commit — so a change can weaken the rules for the next pull request, never for
itself.

A rule triggers when a changed file in the full-pull-request diff matches its
scope; that is the lifecycle's own trigger, and it is why a ``blocking`` rule is
a path-touch gate rather than a content detector. Every trigger goes through
:func:`mergecraft.policy.enforcement.evaluate_enforcement` unchanged, so the
approval gate stays the single verdict authority.

Module: mergecraft.policy.review
Depends: hashlib, subprocess, mergecraft.policy.{enforcement,evidence,evidence_producers,
    exceptions,schema,scoping}

Exports:
    Classes:
        PolicyEvaluation — One run's policy rows, keyed by the diff they judge.
        PolicyBaseUnavailableError — The base commit policy needs is not in the checkout.
        PolicyLoadError — A policy document that could not be read, with its reason.
        PolicySnapshot — The policy documents read for one run, plus provenance.
    Functions:
        ensure_policy_evaluated — Evaluate this run's policy once per diff path.
        evaluate_policy_without_review_diff — Evaluate policy for a run with no review diff.
        evaluate_review_policy — Turn a snapshot and a change set into policy findings.
        load_repo_policy — Read the policy tree under a repository root.
        load_review_policy — Resolve which copy of the policy judges this pull request.
        policy_summary_block — Render the summary block appended to a submission.
        triggered_evidence_keys — The evidence keys the triggered rules require.
"""

from __future__ import annotations

import asyncio
import contextvars
import fnmatch
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from loguru import logger

from mergecraft.analyzers.finding import Finding, make_finding
from mergecraft.classify.path_globs import path_full_matches_glob
from mergecraft.diff.sections import read_patch
from mergecraft.policy.enforcement import evaluate_enforcement
from mergecraft.policy.evidence import evaluate_rule_evidence
from mergecraft.policy.evidence_producers import PolicyEvidence, collect_policy_evidence
from mergecraft.policy.exceptions import (
    PolicyException,
    exception_applies,
    parse_exceptions_document,
)
from mergecraft.policy.schema import (
    PolicyConfigError,
    PolicyRule,
    parse_rules_document,
)
from mergecraft.policy.scoping import ScopeContext, resolve_effective_rules
from mergecraft.utils.git_hardening import git_argv

if TYPE_CHECKING:
    from collections.abc import Collection, Coroutine, Iterable, Sequence

POLICY_DIR_REL = ".mergecraft/policy"
RULES_REL = ".mergecraft/policy/rules.yaml"
EXCEPTIONS_REL = ".mergecraft/policy/exceptions.yaml"

# Reserved ``rule_id`` values for the rows a review synthesises itself.
RULE_UNREADABLE = "policy.unreadable"
RULE_UNEVALUATED = "policy.unevaluated"
RULE_UNVERIFIABLE_SOURCE = "policy.unverifiable_source"
RULE_CHANGED_IN_PR = "policy.changed_in_pr"
RULE_SCOPE_NARROWED = "policy.scope_narrowed"

# Provenance labels a row publishes, so a reader can tell which copy judged it.
SOURCE_HEAD = "head"
SOURCE_OPERATOR = "operator-snapshot"
SOURCE_HEAD_UNCHANGED = "head (unchanged)"
_BASE_SOURCE_PREFIX = "base:"

_POLICY_CATEGORY = "Security & Privacy"
_MAX_PATHS_IN_MESSAGE = 3
_BASE_REF_ENV = "GITHUB_BASE_REF"
# A pre-submit read of a policy document is bounded: these are small YAML files,
# and an unbounded ``git show`` would let a huge blob into the review process.
_MAX_POLICY_BYTES = 1_000_000


@dataclass(frozen=True, slots=True)
class PolicyLoadError:
    """One policy document that could not be loaded, with its reason.

    ``kind`` separates the two ways a document fails, so the row states the
    right thing: a read failure (permission denied, a damaged object, a blob
    past the read cap) is "could not be read", a schema or YAML failure is
    "could not be parsed". Neither is ever reported as the other.

    Attributes:
        path (str): Repo-relative path of the document that failed.
        message (str): The failure's own text, naming what was wrong.
        kind (Literal["read", "parse"]): Which failure this is.
    """

    path: str
    message: str
    kind: Literal["read", "parse"] = "parse"


@dataclass(frozen=True, slots=True)
class PolicySnapshot:
    """The policy documents read for one run, plus where they came from.

    Attributes:
        repo_root (Path): Repository the documents were read from.
        rules (tuple[PolicyRule, ...]): Parsed rules, in document order.
        exceptions (tuple[PolicyException, ...]): Parsed waivers.
        source (str): Provenance label — ``operator-snapshot``, ``base:<sha>``,
            ``head (unchanged)`` or ``head``.
        source_path (str): Repo-relative path of the rules document.
        sha256 (str): Hex digest of the rules document's bytes.
        load_error (str | None): Combined reason when any document failed to read.
        operator_owned (bool): True when the caller captured this copy from a
            tree a pull request cannot write (``pull_request_target``).
        load_errors (tuple[PolicyLoadError, ...]): Per-document failures.
        unverifiable_source (tuple[str, ...]): Policy files the pull request
            changes while no base commit could be read.
        changed_in_pr (tuple[str, ...]): Policy files this pull request changes.
    """

    repo_root: Path
    rules: tuple[PolicyRule, ...] = ()
    exceptions: tuple[PolicyException, ...] = ()
    source: str = SOURCE_HEAD
    source_path: str = RULES_REL
    sha256: str = ""
    load_error: str | None = None
    operator_owned: bool = False
    load_errors: tuple[PolicyLoadError, ...] = ()
    unverifiable_source: tuple[str, ...] = ()
    changed_in_pr: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PolicyEvaluation:
    """One run's policy rows, keyed by the diff they were computed from.

    Attributes:
        diff_path (str): The full-pull-request diff the rows were computed from.
        rows (tuple[Finding, ...]): The policy findings for that diff.
        evidence (PolicyEvidence | None): The evidence the in-run producers
            collected for those rows; ``None`` when no triggered rule required any.
    """

    diff_path: str
    rows: tuple[Finding, ...] = ()
    evidence: PolicyEvidence | None = None


# ---------------------------------------------------------------------------
# loading
# ---------------------------------------------------------------------------


def _parse_rules(text: str) -> list[PolicyRule]:
    return parse_rules_document(text)


def _parse_exceptions(text: str) -> list[PolicyException]:
    return parse_exceptions_document(text)


def _decode(raw: bytes, *, rel: str) -> str:
    """Decode a policy document, refusing bytes no YAML parser should see."""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        msg = f"{rel} is not valid UTF-8: {exc}"
        raise PolicyConfigError(msg) from exc


def _read_document(
    raw: bytes | None,
    *,
    rel: str,
    parse: Any,
) -> tuple[list[Any], PolicyLoadError | None, str]:
    """Parse one document, returning its rows, any error, and its digest."""
    if raw is None:
        return [], None, ""
    digest = sha256(raw).hexdigest()
    try:
        parsed = parse(_decode(raw, rel=rel))
    except (PolicyConfigError, ValueError) as exc:
        return [], PolicyLoadError(path=rel, message=str(exc), kind="parse"), digest
    return list(parsed), None, digest


def _load_error_summary(errors: Sequence[PolicyLoadError]) -> str | None:
    if not errors:
        return None
    return "; ".join(f"{error.path}: {error.message}" for error in errors)


def _read_local(repo_root: Path, rel: str) -> tuple[bytes | None, PolicyLoadError | None]:
    """Read one policy document from the working tree.

    A document that is absent is not an error — its absence is the opt-in
    signal. A document that is present but cannot be read (``PermissionError``,
    an I/O error) is an error: treating it as absent would silently review with
    no rules, which is the fail-open shape this module exists to prevent.

    The document's size is checked before its bytes are pulled into the process:
    a pull request that commits a multi-gigabyte ``rules.yaml`` must cost the
    worker no more than a ``stat``, so an oversized document is refused with the
    same read error the base-blob path raises — never truncated and parsed.

    Returns:
        tuple[bytes | None, PolicyLoadError | None]: The document bytes, and the
        read failure when the document exists but could not be read.
    """
    path = repo_root / rel
    try:
        present = path.is_file()
    except OSError as exc:  # pragma: no cover — ``is_file`` swallows most of these
        logger.warning("policy: could not stat {}: {}", rel, exc)
        return None, PolicyLoadError(
            path=rel, message=f"{rel} could not be read: {exc}", kind="read"
        )
    if not present:
        return None, None
    try:
        size = path.stat().st_size
    except OSError as exc:
        logger.warning("policy: could not stat {}: {}", rel, exc)
        return None, PolicyLoadError(
            path=rel, message=f"{rel} could not be read: {exc}", kind="read"
        )
    if size > _MAX_POLICY_BYTES:
        return None, _oversized_error(rel, size=size)
    try:
        return path.read_bytes(), None
    except OSError as exc:
        logger.warning("policy: could not read {}: {}", rel, exc)
        return None, PolicyLoadError(
            path=rel, message=f"{rel} could not be read: {exc}", kind="read"
        )


def _read_or_error(
    repo_root: Path,
    rel: str,
    *,
    parse: Any,
) -> tuple[list[Any], PolicyLoadError | None, str]:
    """Read and parse one document from the working tree.

    A read failure replaces the parse: there are no bytes to parse, and the
    read error is the one the row must name.
    """
    raw, read_error = _read_local(repo_root, rel)
    rows, parse_error, digest = _read_document(raw, rel=rel, parse=parse)
    return rows, read_error or parse_error, digest


def _commit_exists(repo_root: Path, sha: str) -> bool:
    """Return whether ``sha`` names a commit this checkout can read."""
    if not sha:
        return False
    try:
        completed = subprocess.run(
            git_argv(["rev-parse", "--verify", "--quiet", f"{sha}^{{commit}}"]),
            cwd=repo_root,
            capture_output=True,
            check=False,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return completed.returncode == 0


def _show_at_commit(
    repo_root: Path, sha: str, rel: str
) -> tuple[bytes | None, PolicyLoadError | None]:
    """Read ``rel`` at commit ``sha``, or report why it could not be read.

    Three outcomes are distinct, and only the first is "the base has no rules":
    the path is absent at the commit (``(None, None)``); ``git show`` cannot
    materialize it — a damaged loose object, a partial clone — and the reason is
    reported; or the blob is larger than this module's read cap, which is
    refused rather than truncated and parsed.

    Presence is asked of the tree (``git ls-tree``) and size of the blob
    (``git cat-file -s``), so a commit that still resolves while its blob does
    not cannot be mistaken for a commit that never carried the file.

    Returns:
        tuple[bytes | None, PolicyLoadError | None]: The document bytes, and the
        failure when the document exists at ``sha`` but could not be read.
    """
    spec = f"{sha}:{rel}"
    listing = _git(repo_root, ["ls-tree", sha, "--", rel])
    if listing is None:
        return None, _unreadable_at_commit(rel, sha, "git ls-tree could not run")
    if listing.returncode != 0:
        detail = _git_detail(listing) or f"git ls-tree exited {listing.returncode}"
        return None, _unreadable_at_commit(rel, sha, f"git ls-tree failed: {detail}")
    if not listing.stdout.strip():
        return None, None

    sized = _git(repo_root, ["cat-file", "-s", spec])
    if sized is not None and sized.returncode == 0:
        size = _parse_size(sized.stdout)
        if size is not None and size > _MAX_POLICY_BYTES:
            return None, _oversized_error(rel, size=size, where=sha)

    shown = _git(repo_root, ["show", spec])
    if shown is None:
        return None, _unreadable_at_commit(rel, sha, "git show could not run")
    if shown.returncode != 0:
        detail = _git_detail(shown) or f"git show exited {shown.returncode}"
        return None, _unreadable_at_commit(rel, sha, f"git show failed: {detail}")
    if len(shown.stdout) > _MAX_POLICY_BYTES:
        return None, _oversized_error(rel, size=len(shown.stdout), where=sha)
    return shown.stdout, None


def _unreadable_at_commit(rel: str, sha: str, detail: str) -> PolicyLoadError:
    """Return the load error for a base document this run could not read."""
    logger.warning("policy: could not read {} at {}: {}", rel, sha, detail)
    return PolicyLoadError(
        path=rel,
        message=f"{rel} could not be read at {sha}: {detail}",
        kind="read",
    )


def _oversized_error(rel: str, *, size: int, where: str | None = None) -> PolicyLoadError:
    """Return the read error for a policy document past this module's read cap.

    Shared by the working-tree and base-blob readers so both name the file, its
    size and the cap that stopped them in the same words.
    """
    location = f" at {where}" if where else ""
    logger.warning(
        "policy: refusing {}{}: {} bytes exceeds the {}-byte read cap",
        rel,
        location,
        size,
        _MAX_POLICY_BYTES,
    )
    return PolicyLoadError(
        path=rel,
        message=(
            f"{rel}{location} is {size} bytes, larger than the {_MAX_POLICY_BYTES}-byte "
            "policy read limit, so it was not read"
        ),
        kind="read",
    )


def _git_detail(completed: subprocess.CompletedProcess[bytes]) -> str:
    """Return the first line of a failed git command's stderr."""
    text = completed.stderr.decode("utf-8", errors="replace").strip()
    return text.splitlines()[0].strip() if text else ""


def _parse_size(raw: bytes) -> int | None:
    """Return a ``git cat-file -s`` byte count, or ``None`` when unparseable."""
    try:
        return int(raw.decode("ascii", errors="replace").strip())
    except ValueError:
        return None


def _git(repo_root: Path, args: Sequence[str]) -> subprocess.CompletedProcess[bytes] | None:
    """Run one hardened git command, or ``None`` when it could not run at all."""
    try:
        return subprocess.run(
            git_argv(args),
            cwd=repo_root,
            capture_output=True,
            check=False,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("policy: git {} could not run: {}", " ".join(args[:2]), exc)
        return None


def _path_exists_at_commit(repo_root: Path, sha: str, rel: str) -> bool:
    """Return whether the tree at ``sha`` carries ``rel`` (readable or not)."""
    listing = _git(repo_root, ["ls-tree", sha, "--", rel])
    return listing is not None and listing.returncode == 0 and bool(listing.stdout.strip())


def _base_carries_policy(repo_root: Path, base_sha: str | None) -> bool:
    """Return whether the base commit has a policy document this run would apply."""
    base = (base_sha or "").strip()
    if not base or not _commit_exists(repo_root, base):
        return False
    return any(_path_exists_at_commit(repo_root, base, rel) for rel in (RULES_REL, EXCEPTIONS_REL))


def _read_at_commit(
    repo_root: Path,
    sha: str,
    rel: str,
    *,
    parse: Any,
) -> tuple[list[Any], PolicyLoadError | None, str]:
    """Read and parse one document from a commit, keeping a read failure typed."""
    raw, read_error = _show_at_commit(repo_root, sha, rel)
    rows, parse_error, digest = _read_document(raw, rel=rel, parse=parse)
    return rows, read_error or parse_error, digest


def load_repo_policy(root: Path, *, operator_owned: bool = False) -> PolicySnapshot:
    """Read the policy documents under ``root``; no file means no rules.

    Args:
        root (Path): Repository root holding ``.mergecraft/policy/``.
        operator_owned (bool, optional): True when the caller captured this
            tree before a pull request could write it. Defaults to False.

    Returns:
        PolicySnapshot: The parsed documents plus their provenance and digest.
            A document that does not parse, or that exists but cannot be read,
            is recorded in ``load_errors`` rather than raised, so the review can
            fail closed with a row that names the file and the reason.

    Examples:
        >>> import tempfile
        >>> from pathlib import Path
        >>> load_repo_policy(Path(tempfile.mkdtemp())).rules
        ()
    """
    repo_root = root.resolve()
    rules, rules_error, rules_digest = _read_or_error(repo_root, RULES_REL, parse=_parse_rules)
    exceptions, exceptions_error, _exceptions_digest = _read_or_error(
        repo_root, EXCEPTIONS_REL, parse=_parse_exceptions
    )
    errors = tuple(error for error in (rules_error, exceptions_error) if error is not None)
    return PolicySnapshot(
        repo_root=repo_root,
        rules=tuple(rules),
        exceptions=tuple(exceptions),
        source=SOURCE_OPERATOR if operator_owned else SOURCE_HEAD,
        source_path=RULES_REL,
        sha256=rules_digest,
        load_error=_load_error_summary(errors),
        operator_owned=operator_owned,
        load_errors=errors,
    )


def _policy_paths_in(changed_paths: Iterable[str]) -> tuple[str, ...]:
    """Return the policy files this change set touches, sorted."""
    prefix = f"{POLICY_DIR_REL}/"
    return tuple(
        sorted(
            {path for path in changed_paths if path == POLICY_DIR_REL or path.startswith(prefix)}
        )
    )


def load_review_policy(
    snapshot: PolicySnapshot,
    *,
    base_sha: str | None,
    changed_paths: list[str],
) -> PolicySnapshot:
    """Resolve which copy of the policy judges this pull request.

    An operator-owned snapshot was captured before checkout, so it governs. On
    every other run the rules and exceptions are read from ``base_sha`` — the
    pull request's base commit — because the checked-out head is the pull
    request's own copy and may weaken, waive or delete them. When no base commit
    can be read and the change set touches ``.mergecraft/policy/``, nothing from
    the head is evaluated and the snapshot records that it could not be
    verified; when the change set leaves the policy tree alone, the head copy is
    byte-identical to the base copy and is used.

    Args:
        snapshot (PolicySnapshot): The policy read at run start.
        base_sha (str | None): The base commit id, or ``None`` when unknown.
        changed_paths (list[str]): Every path the pull request changes.

    Returns:
        PolicySnapshot: The snapshot that judges this change, with ``source``,
            ``changed_in_pr`` and, when unverified, ``unverifiable_source`` set.

    Examples:
        >>> import tempfile
        >>> from pathlib import Path
        >>> root = Path(tempfile.mkdtemp())
        >>> load_review_policy(load_repo_policy(root), base_sha=None, changed_paths=[]).rules
        ()
    """
    touched = _policy_paths_in(changed_paths)
    if snapshot.operator_owned:
        return replace(snapshot, changed_in_pr=touched)

    base = (base_sha or "").strip()
    if base and _commit_exists(snapshot.repo_root, base):
        rules, rules_error, rules_digest = _read_at_commit(
            snapshot.repo_root, base, RULES_REL, parse=_parse_rules
        )
        exceptions, exceptions_error, _ = _read_at_commit(
            snapshot.repo_root, base, EXCEPTIONS_REL, parse=_parse_exceptions
        )
        errors = tuple(error for error in (rules_error, exceptions_error) if error is not None)
        return PolicySnapshot(
            repo_root=snapshot.repo_root,
            rules=tuple(rules),
            exceptions=tuple(exceptions),
            source=f"{_BASE_SOURCE_PREFIX}{base}",
            source_path=RULES_REL,
            sha256=rules_digest,
            load_error=_load_error_summary(errors),
            operator_owned=False,
            load_errors=errors,
            changed_in_pr=touched,
        )

    if touched:
        # The pull request owns policy files this run cannot compare against a
        # base: evaluate nothing from the head and say why.
        return replace(
            snapshot,
            rules=(),
            exceptions=(),
            sha256="",
            load_error=None,
            load_errors=(),
            unverifiable_source=touched,
            changed_in_pr=touched,
        )
    return replace(snapshot, source=SOURCE_HEAD_UNCHANGED, changed_in_pr=touched)


# ---------------------------------------------------------------------------
# evaluation
# ---------------------------------------------------------------------------


def _policy_row(
    *,
    rule_id: str,
    severity: str,
    message: str,
    path: str,
    evidence: list[str],
) -> Finding:
    """Build one ``tool="policy"`` finding stamped as introduced by this PR."""
    return make_finding(
        tool="policy",
        rule_id=rule_id,
        category=_POLICY_CATEGORY,
        severity=severity,
        confidence="certain",
        message=message,
        path=path,
        start_line=1,
        end_line=1,
        source="analyzer",
        evidence=evidence,
        introduced_by_pr="true",
    )


def _unreadable_row(error: PolicyLoadError, *, source: str) -> Finding:
    """Build the blocking row for one policy document this run could not load.

    The row states the failure that actually happened — a document that could
    not be read is never described as a document that could not be parsed, and
    the cause (permission, a damaged object, the read cap, a schema error)
    follows it verbatim.
    """
    name = error.path.rsplit("/", 1)[-1]
    verb = "could not be read" if error.kind == "read" else "could not be parsed"
    return _policy_row(
        rule_id=RULE_UNREADABLE,
        severity="Major",
        message=f"Policy file {name} {verb}, so no rule in it was evaluated: {error.message}",
        path=error.path,
        evidence=[f"policy file: {error.path}", f"policy source: {source}"],
    )


def _unevaluated_row(
    diff_path: str,
    *,
    message: str,
    evidence: Sequence[str] | None = None,
) -> Finding:
    """One ``policy.unevaluated`` row, with the message and evidence its caller knows."""
    return _policy_row(
        rule_id=RULE_UNEVALUATED,
        severity="Major",
        message=message,
        path=diff_path,
        evidence=list(evidence or [f"diff: {diff_path}"]),
    )


def _diff_unread_row(diff_path: str, *, detail: str) -> Finding:
    """The ``policy.unevaluated`` row for a review diff this run could not read."""
    return _unevaluated_row(
        diff_path,
        message=(
            f"Policy rules could not be evaluated: the diff {diff_path} could not be "
            f"read ({detail})"
        ),
        evidence=[f"diff: {diff_path}", f"policy source: unavailable ({detail})"],
    )


def _truncated_listing_row(diff_path: str) -> Finding:
    """The ``policy.unevaluated`` row for a files-API listing that hit its page cap."""
    return _unevaluated_row(
        diff_path,
        message=(
            "Policy rules were evaluated on a truncated file listing: the files "
            "API page cap was reached, so files this pull request changes beyond "
            "it were not evaluated"
        ),
        evidence=[f"diff: {diff_path}", "file listing: truncated at the files-API page cap"],
    )


def _unverifiable_row(snapshot: PolicySnapshot) -> Finding:
    files = ", ".join(snapshot.unverifiable_source)
    return _policy_row(
        rule_id=RULE_UNVERIFIABLE_SOURCE,
        severity="Major",
        message=(
            "Policy rules could not be verified: no base commit could be read and this "
            f"pull request changes {files}, so nothing from the pull request's own copy "
            "was evaluated"
        ),
        path=snapshot.unverifiable_source[0],
        evidence=[f"policy file: {path}" for path in snapshot.unverifiable_source],
    )


def _changed_in_pr_row(snapshot: PolicySnapshot) -> Finding:
    files = ", ".join(snapshot.changed_in_pr)
    return _policy_row(
        rule_id=RULE_CHANGED_IN_PR,
        severity="Trivial",
        message=(
            f"This pull request changes {files}; the change takes effect for the next "
            "pull request, after this one merges — the rules judging this pull request "
            "are unchanged"
        ),
        path=snapshot.changed_in_pr[0],
        evidence=[
            *(f"policy change: {path}" for path in snapshot.changed_in_pr),
            f"policy source: {snapshot.source}",
        ],
    )


def _source_evidence(snapshot: PolicySnapshot) -> list[str]:
    return [
        f"policy source: {snapshot.source}",
        f"policy file: {snapshot.source_path} sha256:{snapshot.sha256}",
    ]


def _scope_dimensions(rule: PolicyRule) -> frozenset[str]:
    if rule.scope is None:
        return frozenset()
    dumped = rule.scope.model_dump()
    return frozenset(name for name, value in dumped.items() if value is not None)


def _required_keys(rule: PolicyRule) -> tuple[str, ...]:
    if rule.evidence is None:
        return ()
    return tuple(str(key) for key in rule.evidence.required)


def _unresolved_dimensions(rule: PolicyRule, unresolved: frozenset[str]) -> tuple[str, ...]:
    return tuple(sorted(_scope_dimensions(rule) & unresolved))


def _matched_message(rule: PolicyRule, paths: tuple[str, ...]) -> str:
    shown = paths[:_MAX_PATHS_IN_MESSAGE]
    listed = ", ".join(shown)
    if len(paths) > len(shown):
        listed = f"{listed}, … (+{len(paths) - len(shown)} more)"
    return (
        f"Policy rule {rule.id} ({rule.enforcement}) matched {len(paths)} changed file(s): {listed}"
    )


def _scope_context(
    *,
    org: str,
    repo: str,
    base_ref: str | None,
    path: str,
) -> ScopeContext:
    return ScopeContext(
        org=org,
        repo=repo,
        branch=base_ref or "",
        path=path,
        language="",
        symbol=None,
    )


def _rule_scope_key(rule: PolicyRule) -> str:
    """Return a stable, human-readable key for one rule's declared scope."""
    if rule.scope is None:
        return ""
    dumped = rule.scope.model_dump()
    return ",".join(
        f"{name}={value}" for name, value in sorted(dumped.items()) if value is not None
    )


def _rule_identity(rule: PolicyRule) -> tuple[str, str, str, str, int]:
    """Return the structural identity of an effective rule.

    Two matches merge only when they are the same rule: the id plus everything
    that changes what the rule decides (scope, enforcement, severity, version).
    Sharing an id is not enough — the inheritance model lets one id be declared
    at scopes that never match the same file, and those are two effective rules.
    """
    return (rule.id, _rule_scope_key(rule), rule.enforcement, rule.severity, rule.version)


def _rule_order_key(
    entry: tuple[PolicyRule, str, Sequence[str]],
) -> tuple[str, str, str, str, str, int]:
    """Order rows deterministically: rule id, then source layer, then scope."""
    rule, source_layer, _paths = entry
    return (
        rule.id,
        source_layer,
        _rule_scope_key(rule),
        rule.enforcement,
        rule.severity,
        rule.version,
    )


def _warn_unreachable_repo_scopes(snapshot: PolicySnapshot, *, org: str, repo: str) -> None:
    """Log each rule whose ``org`` or ``repo`` scope can never match this repository.

    Such a rule raises no row on any change here, so without this line an
    operator who mistyped the organization or repository never learns the rule
    is inert. Names compare case-insensitively, as scope resolution does.
    """
    for rule in snapshot.rules:
        scope = rule.scope
        if scope is None:
            continue
        mismatched = [
            f"{name}={declared!r}"
            for name, declared, current in (("org", scope.org, org), ("repo", scope.repo, repo))
            if declared is not None and declared.casefold() != current.casefold()
        ]
        if mismatched:
            logger.warning(
                "policy: rule {} is scoped to {} and never applies to {}/{}",
                rule.id,
                ", ".join(mismatched),
                org,
                repo,
            )


def _narrowed_path_scopes(
    snapshot: PolicySnapshot, *, changed_paths: list[str]
) -> list[tuple[PolicyRule, list[str]]]:
    """Return (and log) each rule whose ``scope.path`` stopped matching a changed path (#1307).

    ``scope.path`` used to be read with :mod:`fnmatch`, where ``*`` also crosses
    ``/``. It now reads the shared repo-path dialect, where ``*`` stays inside
    one segment and ``**`` spans directories. A rule written for the old reading
    (``src/*`` meant to cover ``src/a/b.py``) would otherwise go quiet without a
    trace, so the run log names the rule, the path and the ``**`` form to use,
    and :func:`evaluate_review_policy` records one ``policy.scope_narrowed`` row
    per rule so the review summary says it too.
    """
    narrowed_rules: list[tuple[PolicyRule, list[str]]] = []
    for rule in snapshot.rules:
        pattern = rule.scope.path if rule.scope is not None else None
        if not pattern or "*" not in pattern:
            continue
        narrowed = [
            path
            for path in changed_paths
            if fnmatch.fnmatchcase(path, pattern) and not path_full_matches_glob(pattern, path)
        ]
        if narrowed:
            logger.warning(
                "policy: rule {} scope.path {!r} no longer matches {} ({} path(s)): "
                "`*` stays inside one directory; use `**` to cover nested paths",
                rule.id,
                pattern,
                narrowed[0],
                len(narrowed),
            )
            narrowed_rules.append((rule, narrowed))
    return narrowed_rules


def _scope_narrowed_row(rule: PolicyRule, paths: list[str]) -> Finding:
    pattern = rule.scope.path if rule.scope is not None else ""
    return _policy_row(
        rule_id=RULE_SCOPE_NARROWED,
        severity="Trivial",
        message=(
            f"Policy rule {rule.id} scope.path {pattern!r} does not match {paths[0]}"
            + (f" (+{len(paths) - 1} more)" if len(paths) > 1 else "")
            + ": `*` stays inside one directory, so use `**` to cover nested paths"
        ),
        path=paths[0],
        evidence=[f"rule: {rule.id}", f"scope.path: {pattern}", *(f"path: {p}" for p in paths)],
    )


def _matching_rules(
    snapshot: PolicySnapshot,
    *,
    changed_paths: list[str],
    org: str,
    repo: str,
    base_ref: str | None,
    unresolved: frozenset[str],
) -> list[tuple[PolicyRule, str, tuple[str, ...]]]:
    """Return one entry per effective rule, with only the paths it resolved for.

    A path is appended to the rule that actually resolved for it —
    ``resolve_effective_rules`` still collapses same-id rules within one path
    (the deepest matching scope wins), so a single file never feeds two rows.
    An id declared at scopes that never match the same file yields one entry per
    effective rule, so a strict rule on one path cannot be shadowed by a weaker
    same-id rule seen first, and no row carries a union of paths that did not
    resolve to it.

    Returns:
        list[tuple[PolicyRule, str, tuple[str, ...]]]: Each effective rule, its
        source layer, and its matched paths in sorted order; the list is ordered
        by rule id, then source layer, then scope, so re-evaluating the same
        change set in another file order is identical.
    """
    matched: dict[tuple[str, str, str, str, int], tuple[PolicyRule, str, list[str]]] = {}
    for path in sorted(set(changed_paths)):
        context = _scope_context(org=org, repo=repo, base_ref=base_ref, path=path)
        for entry in resolve_effective_rules(
            list(snapshot.rules),
            context=context,
            unresolved=unresolved,
        ):
            key = _rule_identity(entry.rule)
            existing = matched.get(key)
            if existing is None:
                matched[key] = (entry.rule, entry.source_layer, [path])
            else:
                existing[2].append(path)
    ordered = sorted(matched.values(), key=_rule_order_key)
    return [(rule, source_layer, tuple(paths)) for rule, source_layer, paths in ordered]


def _covering_exceptions(
    snapshot: PolicySnapshot,
    rule: PolicyRule,
    *,
    paths: tuple[str, ...],
    org: str,
    repo: str,
    base_ref: str | None,
    now: datetime,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return ``(waived exception ids, unwaived paths)`` for one triggered rule.

    ``exception_applies`` checks expiry and scope only, so the caller filters on
    ``rule_id`` first; a rule counts as waived only when every matched path is
    covered by an active waiver.
    """
    waived_ids: set[str] = set()
    unwaived: list[str] = []
    for path in paths:
        context = _scope_context(org=org, repo=repo, base_ref=base_ref, path=path)
        covering = [
            exc
            for exc in snapshot.exceptions
            if exc.rule_id == rule.id and exception_applies(exc, context=context, now=now)
        ]
        if not covering:
            unwaived.append(path)
            continue
        waived_ids.update(exc.id for exc in covering)
    return tuple(sorted(waived_ids)), tuple(unwaived)


def _waiver_description(
    snapshot: PolicySnapshot,
    waived_ids: tuple[str, ...],
) -> str:
    by_id = {exc.id: exc for exc in snapshot.exceptions if exc.id in set(waived_ids)}
    parts: list[str] = []
    for exc_id in waived_ids:
        exc = by_id.get(exc_id)
        if exc is None:  # pragma: no cover — ids came from this snapshot
            continue
        parts.append(f"{exc.id} (approver {exc.approver}, expires {exc.expires_at.isoformat()})")
    return "; ".join(parts)


def _present_evidence_lines(
    required: Sequence[str], population: PolicyEvidence | None
) -> list[str]:
    """Return ``evidence present: <key> (<source>: <detail>)`` per required present key."""
    if population is None:
        return []
    lines: list[str] = []
    for key in required:
        record = population.present.get(key)
        if record is not None:
            lines.append(f"evidence present: {key} ({record.source}: {record.detail})")
    return lines


def _absent_reason_lines(missing: Sequence[str], population: PolicyEvidence | None) -> list[str]:
    """Return one line per missing key saying why the producers did not find it."""
    if population is None:
        return []
    return [
        f"why {key} is missing: {population.absent[key]}"
        for key in missing
        if key in population.absent
    ]


def _rule_finding(
    snapshot: PolicySnapshot,
    rule: PolicyRule,
    paths: tuple[str, ...],
    *,
    org: str,
    repo: str,
    base_ref: str | None,
    unresolved: frozenset[str],
    exceptions_trusted: bool,
    now: datetime,
    evidence_population: PolicyEvidence | None = None,
) -> Finding:
    """Turn one triggered rule into exactly one policy finding.

    ``evidence_population`` is what the in-run producers collected. Its present
    keys (key → detail) are the ``available_evidence`` both the enforcement engine
    and the evidence check read; ``None`` means nothing was collected, so every
    required key is missing.
    """
    rule_document = rule.model_dump(mode="json")
    message = _matched_message(rule, paths)
    available = evidence_population.available() if evidence_population is not None else {}
    violation: dict[str, Any] = {
        "rule_id": rule.id,
        "path": paths[0],
        "message": message,
        "severity": rule.severity,
        "rule": rule_document,
        "available_evidence": dict(available),
    }
    enforcement = evaluate_enforcement(rule.enforcement, violation=violation)
    finding = enforcement.finding
    if finding is None:  # pragma: no cover — the engine always builds a row
        msg = f"policy enforcement produced no finding for rule {rule.id}"
        raise RuntimeError(msg)

    evidence = list(finding.evidence)
    evidence.extend(_source_evidence(snapshot))
    evidence.append(f"matched paths: {', '.join(paths)}")
    for dimension in _unresolved_dimensions(rule, unresolved):
        evidence.append(
            f"scope dimension {dimension} is not resolved by this review; it was treated "
            "as matching so the rule cannot fail open"
        )

    required = _required_keys(rule)
    if required:
        evidence.extend(_present_evidence_lines(required, evidence_population))
        outcome = evaluate_rule_evidence(rule_document, available_evidence=dict(available))
        if outcome.status != "satisfied":
            missing = [key for key in required if key not in available]
            message = f"{message}; required evidence missing: {', '.join(missing)}"
            evidence.append(f"required evidence missing: {', '.join(missing)}")
            evidence.extend(_absent_reason_lines(missing, evidence_population))

    severity = finding.severity
    if exceptions_trusted:
        waived_ids, unwaived = _covering_exceptions(
            snapshot,
            rule,
            paths=paths,
            org=org,
            repo=repo,
            base_ref=base_ref,
            now=now,
        )
        if waived_ids and not unwaived:
            severity = "Trivial"
            waiver = _waiver_description(snapshot, waived_ids)
            message = f"Policy rule {rule.id} ({rule.enforcement}) is waived by exception {waiver}"
            evidence.append(f"waived by exception {waiver}")
        elif waived_ids:
            evidence.append(
                f"waived for {len(paths) - len(unwaived)} of {len(paths)} matched path(s); "
                f"still triggered on: {', '.join(unwaived)}"
            )

    return finding.model_copy(
        update={
            "severity": severity,
            "message": message,
            "path": paths[0],
            "evidence": evidence,
            # The trigger *is* a changed file, so attribution is true by
            # construction — and it keeps the causality policy from demoting a
            # server-computed blocker (``apply_causality_policy`` only demotes
            # ``introduced_by_pr == "false"``).
            "introduced_by_pr": "true",
        }
    )


def _unresolved_dimensions_for(base_ref: str | None) -> frozenset[str]:
    """Return the scope dimensions this review cannot resolve (treated as matching)."""
    unresolved = frozenset({"language", "symbol"})
    if not base_ref:
        unresolved = unresolved | {"branch"}
    return unresolved


def triggered_evidence_keys(
    snapshot: PolicySnapshot,
    *,
    changed_paths: list[str],
    org: str,
    repo: str,
    base_ref: str | None,
) -> tuple[str, ...]:
    """Return the evidence keys the rules this change set triggers require, sorted.

    Args:
        snapshot (PolicySnapshot): The snapshot that judges this change.
        changed_paths (list[str]): Every path the pull request changes.
        org (str): Organization slug for scope resolution.
        repo (str): Repository name for scope resolution.
        base_ref (str | None): Base branch name, or ``None`` when unknown.

    Returns:
        tuple[str, ...]: The union of ``evidence.required`` over triggered rules;
            empty when no triggered rule requires evidence.

    Examples:
        >>> import tempfile
        >>> from pathlib import Path
        >>> snapshot = load_repo_policy(Path(tempfile.mkdtemp()))
        >>> triggered_evidence_keys(
        ...     snapshot, changed_paths=["a.py"], org="acme", repo="demo", base_ref=None
        ... )
        ()
    """
    matched = _matching_rules(
        snapshot,
        changed_paths=changed_paths,
        org=org,
        repo=repo,
        base_ref=base_ref,
        unresolved=_unresolved_dimensions_for(base_ref),
    )
    keys: set[str] = set()
    for rule, _source_layer, _paths in matched:
        keys.update(_required_keys(rule))
    return tuple(sorted(keys))


def evaluate_review_policy(
    snapshot: PolicySnapshot,
    *,
    changed_paths: list[str],
    org: str,
    repo: str,
    base_ref: str | None,
    exceptions_trusted: bool,
    now: datetime,
    evidence: PolicyEvidence | None = None,
) -> list[Finding]:
    """Return the policy findings a review records for this change set.

    Args:
        snapshot (PolicySnapshot): The snapshot that judges this change.
        changed_paths (list[str]): Every path the pull request changes.
        org (str): Organization slug for scope resolution.
        repo (str): Repository name for scope resolution.
        base_ref (str | None): Base branch name, or ``None`` when unknown.
        exceptions_trusted (bool): Whether waivers come from an operator-owned
            source. An untrusted waiver set waives nothing.
        now (datetime): Clock used for waiver expiry, so a run is reproducible.
        evidence (PolicyEvidence | None): The evidence the in-run producers
            collected. Its present keys feed both the enforcement engine and the
            evidence check, and each row names its present keys and the reason
            for each missing one. ``None`` means no evidence: every required key
            is missing.

    Returns:
        list[Finding]: One row per triggered **effective** rule — one row for each
        rule that resolved for at least one changed path, so rows may share a
        ``rule_id`` when the same id is declared at scopes that never match the
        same file, and each row's matched-path evidence names only the paths that
        resolved to it. Within a single path, inheritance still collapses same-id
        rules to the deepest matching scope. The synthesised rows for unreadable
        files, an unverifiable source and a policy change made by the pull
        request itself follow the rule rows.

    Examples:
        >>> import tempfile
        >>> from pathlib import Path
        >>> from datetime import UTC, datetime
        >>> snapshot = load_repo_policy(Path(tempfile.mkdtemp()))
        >>> evaluate_review_policy(
        ...     snapshot,
        ...     changed_paths=["src/app.py"],
        ...     org="acme",
        ...     repo="demo",
        ...     base_ref=None,
        ...     exceptions_trusted=True,
        ...     now=datetime(2030, 1, 1, tzinfo=UTC),
        ... )
        []
    """
    rows: list[Finding] = []
    for error in snapshot.load_errors:
        rows.append(_unreadable_row(error, source=snapshot.source))
    if snapshot.unverifiable_source:
        rows.append(_unverifiable_row(snapshot))

    unresolved = _unresolved_dimensions_for(base_ref)
    _warn_unreachable_repo_scopes(snapshot, org=org, repo=repo)
    narrowed_scopes = _narrowed_path_scopes(snapshot, changed_paths=changed_paths)
    matched = _matching_rules(
        snapshot,
        changed_paths=changed_paths,
        org=org,
        repo=repo,
        base_ref=base_ref,
        unresolved=unresolved,
    )
    for rule, _source_layer, paths in matched:
        rows.append(
            _rule_finding(
                snapshot,
                rule,
                paths,
                org=org,
                repo=repo,
                base_ref=base_ref,
                unresolved=unresolved,
                exceptions_trusted=exceptions_trusted,
                now=now,
                evidence_population=evidence,
            )
        )

    rows.extend(_scope_narrowed_row(rule, paths) for rule, paths in narrowed_scopes)
    if snapshot.changed_in_pr:
        rows.append(_changed_in_pr_row(snapshot))
    return rows


def _block_list(rows: Sequence[Finding]) -> str:
    lines = ["### Policy rules", "", "Review enforced these policy rules on this change:", ""]
    for row in rows:
        lines.append(f"- {row.rule_id} — gate severity {row.severity}: {row.message}")
    return "\n".join(lines)


def policy_summary_block(findings: Sequence[Finding]) -> str:
    """Render the *Policy rules* block appended to a submitted summary.

    Args:
        findings (Sequence[Finding]): The policy rows this run computed.

    Returns:
        str: A short markdown block, or ``""`` when the run has no policy rows.
            An agent that wrote "LGTM" over a server-forced
            ``request_changes`` would otherwise publish a contradiction.

    Examples:
        >>> policy_summary_block([])
        ''
    """
    rows = [row for row in findings if row.tool == "policy"]
    if not rows:
        return ""
    return _block_list(rows)


# ---------------------------------------------------------------------------
# run integration
# ---------------------------------------------------------------------------


def _primary_repo_dir(ctx: Any) -> Path:
    from mergecraft.mcp.tool_state import primary_repo_state

    primary = primary_repo_state(ctx.tool_state)
    return Path(primary.dir or Path.cwd())


def _base_ref_from_env() -> str | None:
    return os.environ.get(_BASE_REF_ENV) or None


def _resolve_base_sha(ctx: Any, repo_root: Path) -> str | None:
    """Return the commit whose policy judges this change, or ``None``."""
    from mergecraft.mcp.tool_state import primary_repo_state

    before_sha = (primary_repo_state(ctx.tool_state).before_sha or "").strip()
    if before_sha:
        return before_sha
    base_ref = _base_ref_from_env()
    if not base_ref:
        return None
    try:
        completed = subprocess.run(
            git_argv(["rev-parse", "--verify", "--quiet", f"origin/{base_ref}^{{commit}}"]),
            cwd=repo_root,
            capture_output=True,
            check=False,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    return completed.stdout.decode("utf-8", errors="replace").strip() or None


def _run_policy_snapshot(ctx: Any, repo_root: Path) -> PolicySnapshot:
    """Return the policy read at run start, or read it from ``repo_root``."""
    from mergecraft.config.settings_snapshot import run_scope_settings_snapshot

    settings_snapshot = getattr(ctx, "repo_settings_snapshot", None)
    if settings_snapshot is None:
        settings_snapshot = run_scope_settings_snapshot()
    policy = settings_snapshot.policy if settings_snapshot is not None else None
    if policy is not None:
        return policy
    operator_owned = bool(settings_snapshot.operator_owned) if settings_snapshot else False
    return load_repo_policy(repo_root, operator_owned=operator_owned)


def _changed_paths(diff_path: str) -> list[str]:
    from mergecraft.utils.diff_paths import changed_paths_from_diff

    return changed_paths_from_diff(read_patch(Path(diff_path)))


def _policy_source_says_fail_closed(
    ctx: Any, snapshot: PolicySnapshot, repo_root: Path, *, base_sha: str | None = None
) -> bool:
    """Return whether an unreadable diff must still produce a policy row.

    With nothing loaded from the working tree, a diff that cannot be read is
    usually not a policy input — unless the base commit the run was told about
    carries a policy document. A pull request may have deleted the head copy,
    and the diff is the only way to learn that, so an unreadable diff there
    means the change was never evaluated. An operator-owned snapshot was
    captured from a tree the pull request cannot write: it is the whole policy
    story on its own, so it never makes a diff read fail closed.
    """
    if snapshot.operator_owned:
        return False
    return _base_carries_policy(repo_root, base_sha or _resolve_base_sha(ctx, repo_root))


def _run_sync(awaitable: Coroutine[Any, Any, PolicyEvidence]) -> PolicyEvidence:
    """Run ``awaitable`` to completion from either a sync or an async caller.

    The terminal tools reach the policy seam from async handlers, so a loop may
    already be running: the collection then gets its own loop on a worker thread,
    which keeps this seam synchronous without blocking re-entry into that loop.
    The worker runs in a copy of the caller's context, so run-scope ContextVars
    (the pinned settings snapshot among them) stay visible to the producers.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(awaitable)
    context = contextvars.copy_context()
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(context.run, asyncio.run, awaitable).result()


async def _collect_on_own_loop(ctx: Any, keys: tuple[str, ...]) -> PolicyEvidence:
    """Collect on the loop ``_run_sync`` created, closing its GitHub transport after.

    The GitHub client keeps one transport per event loop; the loop this runs on is
    closed when collection ends, so its transport is closed here, inside it.
    """
    from mergecraft.scm.github import github_client_from_scm

    try:
        return await collect_policy_evidence(ctx, required_keys=keys)
    finally:
        scm = getattr(ctx, "scm", None)
        client = github_client_from_scm(scm) if scm is not None else None
        if client is not None:
            await client.aclose_loop_transport()


def _collect_run_evidence(ctx: Any, keys: Collection[str]) -> PolicyEvidence:
    """Collect ``keys`` through the producers; a failure leaves every key absent."""
    try:
        return _run_sync(_collect_on_own_loop(ctx, tuple(keys)))
    except Exception as exc:  # evidence collection must never fail a review
        logger.warning("policy: evidence collection failed, every key stays absent: {}", exc)
        reason = f"evidence could not be collected: {type(exc).__name__}: {exc}"
        return PolicyEvidence(present={}, absent=dict.fromkeys(keys, reason))


def _has_rules(
    ctx: Any, snapshot: PolicySnapshot, repo_root: Path, *, base_sha: str | None = None
) -> bool:
    """Return whether any rule judges this change set.

    A waiver without a rule waives nothing, so a waiver-only repository has no
    policy to report as unevaluated; a base commit that carries rules still counts.
    """
    return bool(
        snapshot.rules
        or _policy_source_says_fail_closed(ctx, snapshot, repo_root, base_sha=base_sha)
    )


def _policy_is_live(
    ctx: Any, snapshot: PolicySnapshot, repo_root: Path, *, base_sha: str | None = None
) -> bool:
    """Return whether this repository has policy that must judge the change set.

    A policy tree in ``snapshot`` counts, even one that could not be loaded: an
    unreadable document still has to be reported. So does a base commit that
    carries policy, because a pull request can delete the head copy and leave an
    empty tree.
    """
    return bool(
        snapshot.rules
        or snapshot.exceptions
        or snapshot.load_errors
        or _policy_source_says_fail_closed(ctx, snapshot, repo_root, base_sha=base_sha)
    )


def _run_change_set(ctx: Any, diff_path: str) -> tuple[list[str], bool]:
    """Return the paths this run's policy judges, and whether the listing was complete.

    The checkout records every path the pull request changes before the review diff
    loses files to the ignore globs or the diff-line budget, so policy judges the
    same change set the merge commit will have. A caller that supplied its own
    scope has no such record, and the review diff is all this run knows: it is
    unioned with the paths recorded as ignored or unreviewable, which changed but
    were never delivered.

    Args:
        ctx (Any): The run context; ``tool_state`` carries both records.
        diff_path (str): The review diff this run wrote.

    Returns:
        tuple[list[str], bool]: The paths to evaluate, and ``False`` when the files
            API page cap means later paths were never listed.
    """
    from mergecraft.mcp.tool_state import primary_repo_state

    primary = primary_repo_state(ctx.tool_state)
    truncated = bool(ctx.tool_state.coverage.diff_truncated)
    recorded = primary.full_changed_paths
    if recorded is not None:
        return list(recorded), not truncated
    changed = list(
        dict.fromkeys(
            [
                *_changed_paths(diff_path),
                *ctx.tool_state.ignored_review_paths,
                *ctx.tool_state.coverage.unreviewable_paths,
            ]
        )
    )
    return changed, not truncated


def _evaluate_run_policy(ctx: Any) -> tuple[list[Finding], PolicyEvidence | None]:
    from mergecraft.mcp.tool_state import primary_repo_state

    primary = primary_repo_state(ctx.tool_state)
    diff_path = primary.diff_path
    if not diff_path:
        # No review scope yet: the terminal tools refuse anyway, so no verdict
        # can be recorded over an unevaluated policy.
        return [], None
    repo_root = _primary_repo_dir(ctx)
    snapshot = _run_policy_snapshot(ctx, repo_root)
    # The change set is read before the "no policy tree" early return, because it
    # is the only thing that tells a pull request which *deletes* the rules file
    # apart from a repository that never had one: both leave an empty head copy.
    try:
        changed, listing_complete = _run_change_set(ctx, diff_path)
    except (OSError, ValueError) as exc:
        if not _policy_is_live(ctx, snapshot, repo_root):
            # The diff is not a policy input for a repository with no policy
            # tree, so a diff this run cannot read must not fail closed there:
            # it reviews exactly as it did before this feature existed.
            logger.debug("policy: no policy tree and no readable diff, skipping: {}", exc)
            return [], None
        detail = str(exc) or type(exc).__name__
        return [_diff_unread_row(diff_path, detail=detail)], None
    return _evaluate_change_set(
        ctx,
        changed=changed,
        listing_complete=listing_complete,
        label=diff_path,
        base_sha=None,
    )


def _evaluate_change_set(
    ctx: Any,
    *,
    changed: list[str],
    listing_complete: bool,
    label: str,
    base_sha: str | None,
) -> tuple[list[Finding], PolicyEvidence | None]:
    """Evaluate this run's policy on ``changed``: the one evaluator every path uses.

    ``label`` names the change set in log lines and synthesised rows (the review
    diff, or the files listing of a run that has none). ``base_sha`` is the base
    commit the caller pinned; ``None`` resolves it from the run state.
    """
    from mergecraft.mcp.tool_state import primary_repo_state

    primary = primary_repo_state(ctx.tool_state)
    repo_root = _primary_repo_dir(ctx)
    snapshot = _run_policy_snapshot(ctx, repo_root)
    nothing_loaded = not snapshot.rules and not snapshot.exceptions and not snapshot.load_errors
    resolved_base = base_sha or _resolve_base_sha(ctx, repo_root)
    if (
        nothing_loaded
        and not _policy_paths_in(changed)
        and not _policy_is_live(ctx, snapshot, repo_root, base_sha=resolved_base)
    ):
        # No policy tree, no change: a repository without a policy tree reviews
        # exactly as it did before this feature existed, and an untouched empty
        # head tree is that same repository. A base commit that carries policy is
        # *not* an empty tree, though — its rules still judge this change — so
        # that case falls through to source resolution instead of shorting out.
        return [], None

    resolved = load_review_policy(
        snapshot,
        base_sha=resolved_base,
        changed_paths=changed,
    )
    exceptions_trusted = (
        resolved.operator_owned
        or resolved.source.startswith(_BASE_SOURCE_PREFIX)
        or resolved.source == SOURCE_HEAD_UNCHANGED
    )
    base_ref = _base_ref_from_env()
    # Producers run only when a triggered rule requires evidence, and only for
    # the keys those rules name: a repository without such a rule pays no
    # network cost at all.
    keys = triggered_evidence_keys(
        resolved, changed_paths=changed, org=primary.owner, repo=primary.name, base_ref=base_ref
    )
    evidence = _collect_run_evidence(ctx, keys) if keys else None
    rows = evaluate_review_policy(
        resolved,
        changed_paths=changed,
        org=primary.owner,
        repo=primary.name,
        base_ref=base_ref,
        exceptions_trusted=exceptions_trusted,
        now=datetime.now(UTC),
        evidence=evidence,
    )
    if not listing_complete and _has_rules(ctx, resolved, repo_root, base_sha=resolved_base):
        # The files API page cap means later paths were never listed. The known
        # paths are still judged; this row says the rest were not.
        rows = [*rows, _truncated_listing_row(label)]
    if rows:
        logger.info(
            "policy: {} row(s) from {} for {}",
            len(rows),
            resolved.source,
            label,
        )
    return rows, evidence


#: Cache key of a policy evaluation made without a review diff: a run whose
#: agent is skipped (every changed path ignored, a ``skip`` or ``lite`` triage
#: tier, a re-approval, a draft ``lite`` run) never writes one.
_NO_REVIEW_DIFF = "(no review diff: the agent did not review)"


class PolicyBaseUnavailableError(RuntimeError):
    """The base commit whose policy judges the change is not in this checkout."""


def evaluate_policy_without_review_diff(
    ctx: Any, *, changed_paths: list[str], base_sha: str | None
) -> list[Finding]:
    """Evaluate policy for a run that skips the agent before any review diff exists.

    A pull request the agent never sees (every path ignored, a ``skip`` or
    ``lite`` triage tier, a re-approval, a draft ``lite`` run) is still judged
    by its rules: the complete
    changed-path list goes through the same evaluator the review path uses, and
    the rows are cached on the run so the evidence packet and the approval
    check read them as they read any policy row.

    Nothing on such a run has fetched the base commit. Unless the policy is the
    operator's own snapshot, the rules are read from ``base_sha``; when that
    commit is not in the checkout the loader would fall back to the workspace
    copy, which need not be the pull request's base branch. That is refused
    rather than evaluated, so the caller can run the review instead.

    Args:
        ctx (Any): The run's ``ToolContext``.
        changed_paths (list[str]): Every path the pull request changes, from a
            complete listing pinned to the run's head and base.
        base_sha (str | None): The pull request's base commit.

    Returns:
        list[Finding]: The policy rows for the change set; empty when the
            repository has no policy that judges it.

    Raises:
        PolicyBaseUnavailableError: The policy is not operator-owned and
            ``base_sha`` names no commit in the checkout.
    """
    repo_root = _primary_repo_dir(ctx)
    if not _run_policy_snapshot(ctx, repo_root).operator_owned and not _commit_exists(
        repo_root, (base_sha or "").strip()
    ):
        msg = "the pull request's base commit is not in the checkout"
        raise PolicyBaseUnavailableError(msg)
    rows, evidence = _evaluate_change_set(
        ctx,
        changed=list(changed_paths),
        listing_complete=True,
        label="the pull request's files listing",
        base_sha=base_sha,
    )
    ctx.tool_state.policy_evaluation = PolicyEvaluation(
        diff_path=_NO_REVIEW_DIFF, rows=tuple(rows), evidence=evidence
    )
    return rows


def ensure_policy_evaluated(ctx: Any) -> list[Finding]:
    """Include unreviewed locks on both pre-dispatch and checkout skips."""
    from mergecraft.analyzers.finding import make_finding
    from mergecraft.review_policy.ignore_paths import ignored_lockfiles

    rows = _repository_policy_findings(ctx)
    state = ctx.tool_state
    triage = getattr(state, "triage", None)
    if triage is not None and triage.recognizer == "ignorePaths" and triage.tier == "skip":
        locks = ignored_lockfiles(state.ignored_review_paths)
        if locks:
            rows.append(
                make_finding(
                    tool="policy",
                    rule_id="unreviewed-dependency-lockfile",
                    category="Security & Privacy",
                    severity="Major",
                    confidence="certain",
                    message=(
                        "Dependency lockfile changed without automated review. "
                        "A human must verify the dependency changes before merging."
                    ),
                    path=locks[0],
                    start_line=None,
                    end_line=None,
                    source="analyzer",
                    scope="change",
                    introduced_by_pr="true",
                    evidence=locks,
                )
            )
    return rows


def _repository_policy_findings(ctx: Any) -> list[Finding]:
    """Return this run's policy findings, evaluating them once per diff path.

    One computed population serves every seam that decides a verdict: the
    terminal submission, ``validate_submission`` and the evidence packet. The
    result is cached on ``ToolState.policy_evaluation`` keyed by the diff it was
    computed from, so a re-scoped run evaluates again and a rule added to disk
    mid-run cannot change a verdict already being formed. When a triggered rule
    requires evidence, the in-run producers collect it here — once per diff path,
    cached alongside the rows — and work whether or not an event loop is running.

    Args:
        ctx (Any): A ``ToolContext`` or an ``AgentRunContext``. Both carry the
            run's ``ToolState``; the run-scope settings snapshot is used when
            one is installed.

    Returns:
        list[Finding]: The policy rows for the current diff; empty before review
            scope exists and in a repository with no policy tree.

    Examples:
        >>> from mergecraft.mcp.tool_state import init_tool_state
        >>> class _Ctx:
        ...     tool_state = init_tool_state(owner="acme", name="demo", dir=".")
        >>> ensure_policy_evaluated(_Ctx())
        []
    """
    state = ctx.tool_state
    from mergecraft.mcp.tool_state import primary_repo_state

    diff_path = primary_repo_state(state).diff_path
    cached = state.policy_evaluation
    if not diff_path:
        # A run that skipped the agent (every path ignored, a fast-path tier)
        # has no review diff; its policy was evaluated on the complete listing.
        if isinstance(cached, PolicyEvaluation) and cached.diff_path == _NO_REVIEW_DIFF:
            return list(cached.rows)
        return []
    if isinstance(cached, PolicyEvaluation) and cached.diff_path == diff_path:
        return list(cached.rows)
    rows, evidence = _evaluate_run_policy(ctx)
    state.policy_evaluation = PolicyEvaluation(
        diff_path=diff_path, rows=tuple(rows), evidence=evidence
    )
    return list(rows)


__all__ = [
    "EXCEPTIONS_REL",
    "POLICY_DIR_REL",
    "RULES_REL",
    "RULE_CHANGED_IN_PR",
    "RULE_SCOPE_NARROWED",
    "RULE_UNEVALUATED",
    "RULE_UNREADABLE",
    "RULE_UNVERIFIABLE_SOURCE",
    "PolicyBaseUnavailableError",
    "PolicyEvaluation",
    "PolicyLoadError",
    "PolicySnapshot",
    "ensure_policy_evaluated",
    "evaluate_policy_without_review_diff",
    "evaluate_review_policy",
    "load_repo_policy",
    "load_review_policy",
    "policy_summary_block",
    "triggered_evidence_keys",
]
