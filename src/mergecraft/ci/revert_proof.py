"""Parse declared revert-proof receipts and flag weak changed tests.

The Action never runs a consumer's tests (C-D1). This module ingests a finished
receipt describing which changed tests still pass after production paths are
reverted to the merge base while the pull request's test edits are kept, and
attributes findings only to tests the diff touched (C-D4). Undeclared means no
API call. A declared failed check is a finding, never a substitution (C-D2).
Shadow mode keeps weak-test rows out of change-scoped blockers (C-D5). Pass
rates under reverted production are plain Python arithmetic only.

Module: mergecraft.ci.revert_proof
Depends: mergecraft.analyzers.finding, mergecraft.ci.{archive_bounds,evidence},
    mergecraft.review_policy.paths, mergecraft.utils.diff_paths, loguru, pydantic

Exports:
    Classes:
        RevertProofTest — One test row under reverted production.
        ParsedRevertProof — Parser output, including a named skip reason.
        RevertProofIngestResult — Findings, skip reason, substitutions.
    Functions:
        parse_revert_proof_receipt — bounded, strict JSON receipt.
        revert_proof_findings — weak tests on changed paths only.
        collect_ci_revert_proof_findings — declared-artifact ingest (successful-only).
        pass_under_revert_rate — ``passed / total``; ``total=0`` is ``None``.
        junit_xml_to_receipt_tests — pytest JUnit XML → receipt test rows.
        build_revert_proof_receipt_json — emit a bounded receipt document from JUnit.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from io import BytesIO
from typing import TYPE_CHECKING, Any, Final, Literal
from zipfile import BadZipFile, ZipFile

from defusedxml.common import DefusedXmlException
from defusedxml.ElementTree import ParseError, fromstring
from loguru import logger
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from mergecraft.analyzers.finding import Finding, make_finding
from mergecraft.ci.archive_bounds import extract_zip_texts
from mergecraft.ci.evidence import CI_TOOL, GateSubstitution, artifact_ingest_failures
from mergecraft.review_policy.paths import strip_dot_slash_prefix
from mergecraft.utils.diff_paths import changed_paths_from_diff

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from xml.etree.ElementTree import Element

    from mergecraft.mcp.context import ToolContext
    from mergecraft.review_taxonomy import FindingSource
    from mergecraft.utils.github import GitHubClient

SKIP_UNSUPPORTED_REVERT_PROOF_FORMAT = "unsupported_revert_proof_format"

RevertProofStatus = Literal["passed", "failed", "error"]
RevertProofErrorKind = Literal["invalid", "oversized"]

RECEIPT_SCHEMA_ID: Final[str] = "mergecraft.revert-proof/1"
RECEIPT_MAX_BYTES: Final[int] = 1_000_000
RECEIPT_MAX_TESTS: Final[int] = 2_000
RECEIPT_MAX_ID_CHARS: Final[int] = 500
RECEIPT_MAX_PATH_CHARS: Final[int] = 500

_SHA_MAX_CHARS: Final[int] = 128
_FULL_SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")

_CATEGORY = "Maintainability & Code Quality"
_PASSED = "passed"


class RevertProofReceiptError(ValueError):
    """A receipt that was refused; ``kind`` says whether it was malformed or too large."""

    def __init__(self, message: str = "", *, kind: RevertProofErrorKind) -> None:
        self.kind: RevertProofErrorKind = kind
        super().__init__(message or f"revert-proof receipt refused ({kind})")


class RevertProofTest(BaseModel):
    """One changed test and its outcome with production reverted to the merge base."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(min_length=1, max_length=RECEIPT_MAX_ID_CHARS)
    status: RevertProofStatus
    file: str | None = Field(default=None, max_length=RECEIPT_MAX_PATH_CHARS)


class RevertProofReceipt(BaseModel):
    """A parsed receipt: SHAs it was produced for and the tests it lists."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    merge_base_sha: str = Field(max_length=_SHA_MAX_CHARS)
    head_sha: str = Field(max_length=_SHA_MAX_CHARS)
    tests: tuple[RevertProofTest, ...] = Field(max_length=RECEIPT_MAX_TESTS)


class _ReceiptDocument(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", populate_by_name=False)

    schema_id: Literal["mergecraft.revert-proof/1"] = Field(alias="schema")
    merge_base_sha: str = Field(max_length=_SHA_MAX_CHARS)
    head_sha: str = Field(max_length=_SHA_MAX_CHARS)
    tests: tuple[RevertProofTest, ...] = Field(max_length=RECEIPT_MAX_TESTS)


@dataclass(frozen=True, slots=True)
class ParsedRevertProof:
    """Result of parsing one revert-proof receipt."""

    skip_reason: str | None = None
    receipt: RevertProofReceipt | None = None


@dataclass(frozen=True, slots=True)
class RevertProofIngestResult:
    """Findings plus skip / substitution tokens for one ingest pass."""

    findings: list[Finding] = field(default_factory=list)
    skip_reason: str | None = None
    reaches_has_blockers: bool = False
    substitutions: list[GateSubstitution] = field(default_factory=list)


def _norm_path(path: str) -> str:
    return strip_dot_slash_prefix(path.replace("\\", "/"))


def _status_of(raw: object) -> str:
    return str(raw or "").strip().lower()


def _encoded(raw: str | bytes, max_bytes: int) -> bytes:
    if isinstance(raw, bytes):
        if len(raw) > max_bytes:
            raise RevertProofReceiptError(
                f"receipt is oversized: {len(raw)} bytes exceeds the {max_bytes}-byte cap",
                kind="oversized",
            )
        return raw
    if len(raw) > max_bytes:
        raise RevertProofReceiptError(
            f"receipt is oversized: over the {max_bytes}-byte cap", kind="oversized"
        )
    try:
        data = raw.encode("utf-8")
    except UnicodeEncodeError as err:
        raise RevertProofReceiptError("receipt is not valid UTF-8 text", kind="invalid") from err
    if len(data) > max_bytes:
        raise RevertProofReceiptError(
            f"receipt is oversized: {len(data)} UTF-8 bytes exceeds the {max_bytes}-byte cap",
            kind="oversized",
        )
    return data


def _validation_summary(err: ValidationError) -> str:
    errors = err.errors(include_url=False, include_input=False)
    if not errors:
        return "receipt failed validation"
    first = errors[0]
    loc = ".".join(str(part) for part in first.get("loc", ())) or "<document>"
    more = f" (and {len(errors) - 1} more)" if len(errors) > 1 else ""
    return f"receipt failed validation at {loc}: {first.get('type', 'invalid')}{more}"


def _junit_status(case: Element) -> RevertProofStatus:
    tags = {child.tag for child in case}
    if "failure" in tags:
        return "failed"
    if "error" in tags:
        return "error"
    return "passed"


def _junit_node_id(case: Element) -> tuple[str, str]:
    """Return ``(node_id, file)`` for one JUnit testcase (pytest layout)."""
    name = str(case.get("name") or "").strip()
    file_attr = str(case.get("file") or "").strip()
    if file_attr and name:
        node_id = f"{_norm_path(file_attr)}::{name}"
        return node_id, _norm_path(file_attr)
    classname = str(case.get("classname") or "").strip()
    if classname and name:
        file_guess = classname.replace(".", "/") + ".py"
        node_id = f"{_norm_path(file_guess)}::{name}"
        return node_id, _norm_path(file_guess)
    fallback = file_attr or classname or name
    return fallback, _norm_path(file_attr) if file_attr else ""


def junit_xml_to_receipt_tests(xml_text: str) -> tuple[RevertProofTest, ...]:
    """Map pytest JUnit XML to receipt test rows under count bounds."""
    try:
        root = fromstring(xml_text)
    except (ParseError, DefusedXmlException) as err:
        raise RevertProofReceiptError("junit xml is not well-formed", kind="invalid") from err

    rows: list[RevertProofTest] = []
    for case in root.iter("testcase"):
        node_id, file_path = _junit_node_id(case)
        if not node_id.strip():
            continue
        if len(node_id) > RECEIPT_MAX_ID_CHARS:
            raise RevertProofReceiptError(
                f"junit testcase id exceeds {RECEIPT_MAX_ID_CHARS} characters", kind="invalid"
            )
        file_value = file_path or None
        if file_value and len(file_value) > RECEIPT_MAX_PATH_CHARS:
            raise RevertProofReceiptError(
                f"junit testcase file exceeds {RECEIPT_MAX_PATH_CHARS} characters", kind="invalid"
            )
        rows.append(
            RevertProofTest(
                id=node_id,
                status=_junit_status(case),
                file=file_value,
            )
        )
    if len(rows) > RECEIPT_MAX_TESTS:
        raise RevertProofReceiptError(
            f"junit lists more than {RECEIPT_MAX_TESTS} tests", kind="oversized"
        )
    return tuple(rows)


def build_revert_proof_receipt_json(
    *,
    merge_base_sha: str,
    head_sha: str,
    junit_xml: str,
) -> str:
    """Build a ``mergecraft.revert-proof/1`` JSON document from JUnit XML."""
    tests = junit_xml_to_receipt_tests(junit_xml)
    payload = {
        "schema": RECEIPT_SCHEMA_ID,
        "merge_base_sha": merge_base_sha,
        "head_sha": head_sha,
        "tests": [
            {
                "id": row.id,
                "status": row.status,
                **({"file": row.file} if row.file else {}),
            }
            for row in tests
        ],
    }
    return json.dumps(payload, separators=(",", ":"))


def parse_revert_proof_receipt(
    raw: str | bytes, *, max_bytes: int = RECEIPT_MAX_BYTES
) -> RevertProofReceipt:
    """Parse a revert-proof receipt under size, count, and shape bounds."""
    data = _encoded(raw, max_bytes)
    try:
        text = bytes(data).decode("utf-8")
    except UnicodeDecodeError as err:
        raise RevertProofReceiptError("receipt is not valid UTF-8 text", kind="invalid") from err
    try:
        document = _ReceiptDocument.model_validate_json(text, strict=True)
    except ValidationError as err:
        raise RevertProofReceiptError(_validation_summary(err), kind="invalid") from err
    return RevertProofReceipt(
        merge_base_sha=document.merge_base_sha,
        head_sha=document.head_sha,
        tests=document.tests,
    )


def parse_revert_proof_artifact(text: str, filename: str = "") -> ParsedRevertProof:
    """Parse a receipt document from artifact text, or record an unsupported skip."""
    lowered = filename.lower()
    stripped = text.lstrip()
    if not (lowered.endswith(".json") or stripped.startswith(("{", "["))):
        return ParsedRevertProof(skip_reason=SKIP_UNSUPPORTED_REVERT_PROOF_FORMAT)
    try:
        receipt = parse_revert_proof_receipt(text)
    except RevertProofReceiptError:
        return ParsedRevertProof(skip_reason=SKIP_UNSUPPORTED_REVERT_PROOF_FORMAT)
    except json.JSONDecodeError:
        return ParsedRevertProof(skip_reason=SKIP_UNSUPPORTED_REVERT_PROOF_FORMAT)
    return ParsedRevertProof(receipt=receipt)


def pass_under_revert_rate(passed: int, total: int) -> float | None:
    """Return ``passed / total``, or ``None`` when ``total`` is zero."""
    if total == 0:
        return None
    return passed / total


def _is_test_path(path: str) -> bool:
    norm = _norm_path(path)
    if not norm:
        return False
    return (
        norm.startswith(("tests/", "test_"))
        or "/tests/" in norm
        or "/test_" in norm
        or norm.endswith(("_test.py", "_test.ts", "_test.js", "_test.tsx", "_test.jsx"))
    )


def changed_test_paths_from_diff(diff: str) -> frozenset[str]:
    """Return normalized test file paths touched by ``diff``."""
    paths = {_norm_path(path) for path in changed_paths_from_diff(diff) if _is_test_path(path)}
    return frozenset(paths)


def _test_file_from_id(test_id: str) -> str:
    """Extract a repo-relative file path from a pytest-style node id when present."""
    head = test_id.split("::", 1)[0].strip()
    return _norm_path(head) if head else ""


def _test_matches_changed(test: RevertProofTest, changed: frozenset[str]) -> bool:
    if not changed:
        return False
    candidates: set[str] = set()
    if test.file:
        candidates.add(_norm_path(test.file))
    from_id = _test_file_from_id(test.id)
    if from_id:
        candidates.add(from_id)
    return bool(candidates & changed)


def _full_sha(value: str) -> str | None:
    lowered = value.strip().lower()
    return lowered if _FULL_SHA.fullmatch(lowered) else None


def receipt_matches(receipt: RevertProofReceipt, *, merge_base_sha: str, head_sha: str) -> bool:
    """Whether the receipt was produced for exactly this merge base and head."""
    pairs = ((receipt.merge_base_sha, merge_base_sha), (receipt.head_sha, head_sha))
    for theirs, ours in pairs:
        left, right = _full_sha(theirs), _full_sha(ours)
        if left is None or right is None or left != right:
            return False
    return True


def _shadow_scope(mode: str) -> Literal["run", "change"]:
    return "run" if mode == "shadow" else "change"


def revert_proof_findings(
    parsed: ParsedRevertProof,
    *,
    diff: str = "",
    source: FindingSource = "ci",
    mode: str = "shadow",
    merge_base_sha: str = "",
    head_sha: str = "",
) -> RevertProofIngestResult:
    """Emit weak-test findings for changed tests that still pass under reverted production."""
    if parsed.skip_reason is not None:
        return RevertProofIngestResult(skip_reason=parsed.skip_reason)

    receipt = parsed.receipt
    if receipt is None:
        return RevertProofIngestResult(skip_reason=SKIP_UNSUPPORTED_REVERT_PROOF_FORMAT)

    if (
        merge_base_sha.strip()
        and head_sha.strip()
        and not receipt_matches(receipt, merge_base_sha=merge_base_sha, head_sha=head_sha)
    ):
        return RevertProofIngestResult()

    changed = changed_test_paths_from_diff(diff)
    if diff.strip() and not changed:
        return RevertProofIngestResult()

    attributed: list[tuple[str, RevertProofTest]] = []
    passed = 0
    total = 0
    for row in receipt.tests:
        if not _test_matches_changed(row, changed):
            continue
        total += 1
        status = _status_of(row.status)
        if status == _PASSED:
            passed += 1
            path = _norm_path(row.file or _test_file_from_id(row.id) or row.id)
            attributed.append((path or row.id, row))

    if not attributed:
        rate = pass_under_revert_rate(passed, total)
        skip = None
        if rate is not None:
            skip = f"revert_proof_pass_rate={rate:g}"
        return RevertProofIngestResult(skip_reason=skip)

    findings: list[Finding] = []
    for path, item in attributed:
        message = (
            f"Changed test `{item.id}` still passes with production reverted — "
            "test does not exercise the change"
        )
        findings.append(
            make_finding(
                tool=CI_TOOL,
                rule_id="revert-proof-weak",
                category=_CATEGORY,
                severity="Minor",
                confidence="certain",
                message=message,
                path=path,
                start_line=1,
                end_line=1,
                source=source,
                evidence=[
                    f"test_id={item.id}",
                    f"status={item.status}",
                    f"schema={RECEIPT_SCHEMA_ID}",
                    *(
                        [f"pass_under_revert_rate={rate}"]
                        if (rate := pass_under_revert_rate(passed, total)) is not None
                        else []
                    ),
                ],
                introduced_by_pr="true",
                scope=_shadow_scope(mode),
            )
        )

    reaches = False if mode == "shadow" else bool(findings)
    return RevertProofIngestResult(findings=findings, reaches_has_blockers=reaches)


def _missing_artifact_finding(name: str, *, source: FindingSource) -> Finding:
    return make_finding(
        tool=CI_TOOL,
        rule_id="revert-proof/missing-artifact",
        category="Stability & Availability",
        severity="Minor",
        confidence="certain",
        message=f"Declared revert-proof artifact `{name}` was not uploaded by a successful run",
        path="",
        start_line=1,
        end_line=1,
        source=source,
        evidence=[f"artifact={name}"],
        introduced_by_pr="unknown",
        scope="run",
    )


def _documents_from_zip(archive: bytes) -> list[tuple[str, str]]:
    def _keep(name: str) -> bool:
        lowered = name.lower()
        if name.endswith("/"):
            return False
        return not lowered.endswith((".png", ".jpg", ".jpeg", ".gif", ".woff", ".ttf"))

    texts = extract_zip_texts(archive, name_filter=_keep)
    names: list[str] = []
    try:
        with ZipFile(BytesIO(archive)) as zf:
            names = [info.filename for info in zf.infolist() if _keep(info.filename)]
    except (BadZipFile, OSError):
        names = []
    named: list[tuple[str, str]] = []
    for index, text in enumerate(texts):
        filename = names[index] if index < len(names) else ""
        named.append((filename, text))
    return named


def _mode_from_context(ctx: ToolContext) -> str:
    snapshot = ctx.repo_settings_snapshot
    if snapshot is None:
        return "shadow"
    return snapshot.settings.revert_proof.mode


def _shas_from_context(ctx: ToolContext) -> tuple[str, str]:
    event = ctx.gh_event if isinstance(ctx.gh_event, dict) else {}
    pull = event.get("pull_request")
    base_sha = ""
    head_sha = ""
    if isinstance(pull, dict):
        base = pull.get("base")
        head = pull.get("head")
        if isinstance(base, dict):
            raw = base.get("sha")
            if isinstance(raw, str):
                base_sha = raw.strip()
        if isinstance(head, dict):
            raw = head.get("sha")
            if isinstance(raw, str):
                head_sha = raw.strip()
    from mergecraft.mcp.tool_state import primary_repo_state

    state = primary_repo_state(ctx.tool_state)
    if not head_sha and state.checkout_sha:
        head_sha = str(state.checkout_sha).strip()
    return base_sha, head_sha


async def collect_ci_revert_proof_findings(
    ctx: ToolContext,
    *,
    client: GitHubClient,
    runs: Sequence[Mapping[str, Any]],
    artifacts: Sequence[str],
    diff: str = "",
    check_runs: Sequence[Mapping[str, Any]] | None = None,
) -> RevertProofIngestResult:
    """Ingest declared, successful revert-proof artifacts for this head.

    Empty ``artifacts`` makes no GitHub call (C-D2). A declared check that
    failed becomes a finding and never a gate substitution. Safe to schedule
    concurrently with the same ``client`` — this function does not rebind
    tokens or close the client.
    """
    wanted = [name.strip() for name in artifacts if name.strip()]
    if not wanted:
        return RevertProofIngestResult()

    wanted_set = set(wanted)
    findings, failed_names = artifact_ingest_failures(check_runs, wanted_set)
    download_names = wanted_set - failed_names
    parsed_rows: list[ParsedRevertProof] = []
    ingested_names: set[str] = set()
    merge_base_sha, head_sha = _shas_from_context(ctx)
    mode = _mode_from_context(ctx)

    if download_names:
        for run in runs:
            run_id = run.get("id")
            if not isinstance(run_id, int):
                continue
            try:
                listed = await ctx.scm.list_workflow_run_artifacts(
                    ctx.repo.owner, ctx.repo.name, run_id
                )
            except Exception as listing_err:
                logger.warning(
                    "ci evidence: revert-proof listing failed for run {} — {}",
                    run_id,
                    listing_err,
                )
                continue
            if listed.incomplete:
                logger.warning(
                    "ci evidence: revert-proof listing truncated for run {} — not treating as complete",
                    run_id,
                )
                continue
            for artifact in listed.items:
                name = str(artifact.get("name") or "")
                artifact_id = artifact.get("id")
                if name not in download_names or not isinstance(artifact_id, int):
                    continue
                try:
                    archive = await client.download_artifact_zip(
                        ctx.repo.owner, ctx.repo.name, artifact_id
                    )
                except Exception as artifact_err:
                    logger.warning(
                        "ci evidence: revert-proof artifact {} ingest failed — {}",
                        name,
                        artifact_err,
                    )
                    continue
                ingested_names.add(name)
                for filename, document in _documents_from_zip(archive):
                    parsed_rows.append(parse_revert_proof_artifact(document, filename=filename))

    weak_findings: list[Finding] = []
    reaches = False
    skip_reason: str | None = None
    for parsed in parsed_rows:
        result = revert_proof_findings(
            parsed,
            diff=diff,
            source="ci",
            mode=mode,
            merge_base_sha=merge_base_sha,
            head_sha=head_sha,
        )
        weak_findings.extend(result.findings)
        if result.skip_reason and skip_reason is None and not result.findings:
            skip_reason = result.skip_reason
        reaches = reaches or result.reaches_has_blockers

    missing = download_names - ingested_names
    if check_runs is not None and missing:
        findings.extend(_missing_artifact_finding(name, source="ci") for name in sorted(missing))

    combined = [*findings, *weak_findings]
    if mode == "shadow":
        reaches = False
    return RevertProofIngestResult(
        findings=combined,
        skip_reason=skip_reason if not weak_findings else None,
        reaches_has_blockers=reaches,
        substitutions=[],
    )


__all__ = [
    "RECEIPT_MAX_BYTES",
    "RECEIPT_SCHEMA_ID",
    "SKIP_UNSUPPORTED_REVERT_PROOF_FORMAT",
    "ParsedRevertProof",
    "RevertProofIngestResult",
    "RevertProofReceipt",
    "RevertProofReceiptError",
    "RevertProofTest",
    "build_revert_proof_receipt_json",
    "changed_test_paths_from_diff",
    "collect_ci_revert_proof_findings",
    "junit_xml_to_receipt_tests",
    "parse_revert_proof_artifact",
    "parse_revert_proof_receipt",
    "pass_under_revert_rate",
    "receipt_matches",
    "revert_proof_findings",
]
