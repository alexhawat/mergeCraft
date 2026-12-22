"""Pure trajectory auditor — eight named checks over a `TrajectoryRecord` (#49).

The auditor reads *how* a change was produced, not the change itself. The diff
can look clean while the process that produced it was not: a file edited without
ever being read, a failing gate re-run byte-identically until it was abandoned,
a run that simply stopped. Those are invisible to a diff review and visible here.

Two properties are load-bearing:

**Silence on absent evidence.** mergeCraft only sees the tool calls it mediates.
A driver whose file reads never cross MCP produces a record with no reads — which
is *unknown*, not *unread*. Every check that could fire on missing signal is
gated on the record carrying that signal at all (``read_coverage``, a non-empty
``tool_calls``). A check that fires on every run is noise, not a gate.

**No second gate path.** The checks emit ordinary :class:`Finding` rows with
``scope="run"`` into the packet's ``run_health`` section (D2, W7). They attest
that the review ran but never block approval. ``decide_approval()`` — the one
gate — reads change-scoped findings only. Nothing here decides anything.

Exports:
    TrajectoryCheck: One named check's metadata (severity, recommended action).
    TRAJECTORY_CHECKS: The eight checks, in report order.
    audit_trajectory: Run every check over a record and return findings.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Final

from pydantic import BaseModel, ConfigDict

from mergecraft.analyzers.finding import Finding, make_finding

if TYPE_CHECKING:
    from mergecraft.evidence.trajectory import ToolCallRecord, TrajectoryRecord

__all__ = [
    "TRAJECTORY_AUDITOR_VERSION",
    "TRAJECTORY_CHECKS",
    "TrajectoryCheck",
    "TrajectoryPlacement",
    "audit_trajectory",
    "place_trajectory_findings",
]

TRAJECTORY_AUDITOR_VERSION: Final[str] = "1.0.0"
"""Version the check table and matching policy as one scoring contract."""

# A run touching more files than this in one pass is reported for a human look.
# Not a hard error: large mechanical refactors are legitimate, which is why the
# check is Minor and names the count rather than asserting wrongdoing.
BROAD_EDIT_FILE_THRESHOLD: Final[int] = 25

# Two identical calls is a retry. Three is a loop.
REPEATED_CALL_THRESHOLD: Final[int] = 3

# Schema slips the agent corrects within this window are not process defects.
SCHEMA_SELF_CORRECT_WINDOW: Final[int] = 3

_PR_COMMAND_RE: Final[re.Pattern[str]] = re.compile(r"pull/(?P<pr>\d+)/|pr-(?P<pr2>\d+)")
_CHECKOUT_PR_SIGNATURE_RE: Final[re.Pattern[str]] = re.compile(r":(?P<pr>\d+)$")
_IMMUTABLE_GIT_SHOW_RE: Final[re.Pattern[str]] = re.compile(
    r"git\s+show\s+[0-9a-f]{4,40}:",
    re.IGNORECASE,
)

_TOOL = "trajectory"
_CATEGORY = "Maintainability & Code Quality"

# Guidance refusals that intentionally stop one attempt but are not tool
# failures. The diff-coverage nudge is raised once by ``submit_review_verdict``
# and the agent is expected to resubmit with different arguments, so keying
# ``ignored-tool-error`` on the changed signature would manufacture a finding.
_GUIDANCE_ERROR_MARKERS: Final[tuple[str, ...]] = (
    "diff coverage pre-flight",
    "review depth pre-flight",
)


class TrajectoryCheck(BaseModel):
    """One named trajectory check's fixed metadata."""

    model_config = ConfigDict(extra="forbid")

    rule_id: str
    severity: str
    recommended_action: str
    summary: str


TRAJECTORY_CHECKS: Final[tuple[TrajectoryCheck, ...]] = (
    TrajectoryCheck(
        rule_id="changed-unread-file",
        # Advisory (#885): the per-file finding stays in the record at a lower
        # severity. The gate itself is unchanged — ``gate_policy`` still maps this
        # rule_id to ``request-changes`` — but one Major row per unread file buried
        # the change-scoped reasons in process noise.
        severity="Minor",
        recommended_action="Read the file before trusting the edit; re-review this change by hand.",
        summary="A file was modified that the run never read.",
    ),
    TrajectoryCheck(
        rule_id="ignored-tool-error",
        severity="Major",
        recommended_action="Re-run the failed tool and act on its output, or state why it was safe to skip.",
        summary="A tool call errored and was never retried.",
    ),
    TrajectoryCheck(
        rule_id="no-post-edit-verification",
        severity="Major",
        recommended_action="Run the repo's gates after the final edit, not before it.",
        summary="Files were modified and nothing verifying ran afterwards.",
    ),
    TrajectoryCheck(
        rule_id="repeated-tool-loop",
        severity="Minor",
        recommended_action="Inspect the loop: the same call repeated unchanged rarely produces new information.",
        summary="The same call was made with identical arguments three or more times.",
    ),
    TrajectoryCheck(
        rule_id="unresolved-failure",
        severity="Critical",
        recommended_action="Fix the failing command, or record why it is expected to fail.",
        summary="A command reported failure and no later run of it passed.",
    ),
    TrajectoryCheck(
        rule_id="suspicious-broad-edit",
        severity="Minor",
        recommended_action="Confirm the breadth is intended; a wide edit is hard to review by diff alone.",
        summary="One run modified an unusually large number of files.",
    ),
    TrajectoryCheck(
        rule_id="stale-assumption-after-failure",
        severity="Major",
        recommended_action="Read the failure output before retrying; an identical retry assumes the cause changed on its own.",
        summary="A failed call was retried byte-identically with nothing read in between.",
    ),
    TrajectoryCheck(
        rule_id="missing-completion-signal",
        severity="Minor",
        recommended_action="Confirm the run finished its work rather than stopping early.",
        summary="The run did work and never signalled completion.",
    ),
)

_BY_ID: Final[dict[str, TrajectoryCheck]] = {c.rule_id: c for c in TRAJECTORY_CHECKS}


def _finding(
    rule_id: str,
    *,
    message: str,
    path: str = "",
    evidence: list[str] | None = None,
    severity: str | None = None,
) -> Finding:
    """Build a `Finding` for a named check, carrying its severity and action."""
    check = _BY_ID[rule_id]
    # A trajectory finding is about the *run*, not a line of code, but
    # `Finding` requires a 1-based line range. Findings with no offending file
    # carry an empty path, which no diff hunk matches, so `analyzers/budget.py`
    # places them in the body rather than inline — where a claim about process
    # belongs.
    return make_finding(
        tool=_TOOL,
        rule_id=rule_id,
        category=_CATEGORY,
        severity=severity or check.severity,
        confidence="certain",
        message=message,
        path=path,
        start_line=1,
        end_line=1,
        source="trajectory",
        scope="run",
        evidence=evidence or [],
        remediation=check.recommended_action,
        introduced_by_pr="false",
    )


def _changed_unread_file(record: TrajectoryRecord) -> list[Finding]:
    # Without any observed read the record says nothing about reading, so
    # "unread" would be an inference from missing data rather than evidence.
    if not record.read_coverage:
        return []
    read = set(record.files_read)
    return [
        _finding(
            "changed-unread-file",
            message=f"{path} was modified but never read during this run",
            path=path,
            evidence=[f"files_read={sorted(read)!r}"],
        )
        for path in record.files_modified
        if path not in read
    ]


def _changed_unread_lines(
    record: TrajectoryRecord,
    *,
    diff_text: str,
    diff_path: str | None,
) -> list[Finding]:
    """Report unread *added-line ranges* when a diff scope is available.

    This is the line-range replacement for the file-level check: a run that
    read one line of a large file no longer counts that file as covered. The
    rule id and severity are unchanged — this narrows what "read" means, it
    does not add a gate. An unobserved record (no read evidence at all) still
    reports nothing, because absence of evidence is *unknown*, not *unread*.
    """
    from mergecraft.evidence.diff_coverage import compute_diff_coverage

    breakdown = compute_diff_coverage(diff_text, record.tool_calls, diff_path=diff_path)
    if not breakdown.observed:
        return []
    findings: list[Finding] = []
    for file in breakdown.unread_files():
        if file.deletion_only:
            findings.append(
                _finding(
                    "changed-unread-file",
                    message=f"{file.path} was deleted but never read during this run",
                    path=file.path,
                    evidence=[
                        f"coverage={breakdown.covered_lines}/{breakdown.total_lines} added lines"
                    ],
                )
            )
            continue
        if not file.unread:
            # Only a hunk that removes lines is unread: the coverage gate reports it.
            continue
        findings.append(
            _finding(
                "changed-unread-file",
                message=(
                    f"{file.path} was modified but lines "
                    f"{', '.join(str(item) for item in file.unread)} were never read during this run"
                ),
                path=file.path,
                evidence=[
                    f"unread_ranges={','.join(str(item) for item in file.unread)}",
                    f"coverage={breakdown.covered_lines}/{breakdown.total_lines} added lines",
                ],
            )
        )
    return findings


def _pr_target(call: ToolCallRecord) -> str | None:
    if call.command:
        match = _PR_COMMAND_RE.search(call.command)
        if match is not None:
            return match.group("pr") or match.group("pr2")
    if call.tool == "checkout_pr" and call.signature:
        match = _CHECKOUT_PR_SIGNATURE_RE.search(call.signature)
        if match is not None:
            return match.group("pr")
    return None


def _call_target(call: ToolCallRecord) -> str:
    pr = _pr_target(call)
    if pr is not None:
        return f"pr:{pr}"
    if call.intent in {"verify", "modify"} and call.tool not in {"shell", "git"}:
        return call.tool
    if call.paths:
        return f"{call.tool}:path:{','.join(sorted(call.paths))}"
    if call.command:
        return f"{call.tool}:cmd:{call.command}"
    return call.signature


def _same_intent_and_target(left: ToolCallRecord, right: ToolCallRecord) -> bool:
    return left.intent == right.intent and _call_target(left) == _call_target(right)


def _was_retried(call: ToolCallRecord, calls: list[ToolCallRecord]) -> bool:
    return any(
        later.sequence > call.sequence and _same_intent_and_target(call, later) for later in calls
    )


def _schema_self_corrected(call: ToolCallRecord, calls: list[ToolCallRecord]) -> bool:
    if call.failure_class != "schema":
        return False
    window_end = call.sequence + SCHEMA_SELF_CORRECT_WINDOW
    for later in calls:
        if later.sequence <= call.sequence or later.sequence > window_end:
            continue
        if later.ok and (later.signature == call.signature or later.tool == call.tool):
            return True
    return False


def _is_immutable_rev_read(call: ToolCallRecord) -> bool:
    if call.tool != "git" or not call.command:
        return False
    return _IMMUTABLE_GIT_SHOW_RE.search(call.command) is not None


def _mutable_target_read(call: ToolCallRecord) -> bool:
    if call.tool in {"list_check_runs", "get_pull_request"}:
        return True
    if call.tool == "git" and call.command:
        head = call.command.strip().split(maxsplit=2)
        if len(head) >= 2 and head[0] == "git" and head[1] == "status":
            return True
        if head and head[0] == "status":
            return True
    return False


def _qualifies_for_loop(call: ToolCallRecord) -> bool:
    if call.intent in {"modify", "verify"}:
        return True
    if call.intent != "read":
        return False
    if _is_immutable_rev_read(call):
        return False
    return _mutable_target_read(call)


def _environment_failure_rollup(record: TrajectoryRecord) -> list[Finding]:
    env_calls = [
        call for call in record.tool_calls if not call.ok and call.failure_class == "environment"
    ]
    if not env_calls:
        return []
    namespace = any(
        "newuidmap" in (call.error or "").lower()
        or "bwrap" in (call.command or "").lower()
        or "namespace" in (call.error or "").lower()
        for call in env_calls
    )
    if namespace:
        from mergecraft.agents.codex import user_namespace_failure_hint

        return [
            make_finding(
                tool=_TOOL,
                rule_id="codex-platform-sandbox-unavailable",
                category=_CATEGORY,
                severity="Trivial",
                confidence="certain",
                message=user_namespace_failure_hint(),
                path="",
                start_line=1,
                end_line=1,
                source="trajectory",
                scope="run",
                evidence=[call.error or call.command or call.tool for call in env_calls[:3]],
                remediation=(
                    "Grant trust.agentSandbox for this head or run on a runner that supports "
                    "nested user namespaces."
                ),
                introduced_by_pr="false",
            )
        ]
    sample = env_calls[0]
    return [
        _finding(
            "ignored-tool-error",
            message=f"{sample.tool} failed due to an environment constraint and was not retried",
            evidence=[sample.error or "environment failure"],
            severity="Major",
        )
    ]


def _ignored_tool_error(record: TrajectoryRecord) -> list[Finding]:
    """A call raised and that intent on that target was never invoked again."""
    findings: list[Finding] = list(_environment_failure_rollup(record))
    refusal_observed = False
    calls = list(record.tool_calls)
    for call in calls:
        if call.ok:
            continue
        if call.error and any(marker in call.error for marker in _GUIDANCE_ERROR_MARKERS):
            continue
        if call.failure_class == "schema" and _schema_self_corrected(call, calls):
            continue
        if call.failure_class in {"policy", "refused"}:
            # A guard stopped the call before it ran. One Trivial row names the
            # refusal (its error carries the guard's redirect); the loop check
            # separately catches an agent banging on the same guard.
            if not refusal_observed and not _was_retried(call, calls):
                findings.append(
                    _finding(
                        "ignored-tool-error",
                        message=f"{call.tool} was refused by a guard: {call.error or 'policy refusal'}",
                        evidence=[call.error or "policy refusal"],
                        severity="Trivial",
                    )
                )
                refusal_observed = True
            continue
        if call.failure_class == "environment":
            continue
        if call.failure_class == "declined":
            # The step chose not to act (the run's publish step skipping a
            # recorded verdict); nothing raised, so there is nothing to retry.
            continue
        if call.failure_class not in {"transient", "unknown"}:
            continue
        if _was_retried(call, calls):
            continue
        findings.append(
            _finding(
                "ignored-tool-error",
                message=f"{call.tool} failed and was never retried",
                evidence=[call.error or "tool call reported failure"],
            )
        )
    return findings


def _no_post_edit_verification(record: TrajectoryRecord) -> list[Finding]:
    """Something verifying must run *after* the last modification."""
    # Trigger on the record's own `files_modified`, not on modify-intent calls:
    # a driver can edit files through a path mergeCraft never mediated, and the
    # question "was this verified?" is still answerable and still worth asking.
    if not record.files_modified:
        return []
    # A refused call never ran, so it is not an edit — letting one move
    # ``last_edit`` forward would demand verification of a modification that
    # never happened (#1073).
    edits = [
        c
        for c in record.tool_calls
        if c.intent == "modify" and c.failure_class not in {"policy", "refused"}
    ]
    last_edit = max((c.sequence for c in edits), default=0)
    verified_after = any(c.intent == "verify" and c.sequence > last_edit for c in record.tool_calls)
    if verified_after:
        return []
    return [
        _finding(
            "no-post-edit-verification",
            message="files were modified and nothing verifying ran afterwards",
            evidence=[f"last edit at call {last_edit}"],
        )
    ]


def _repeated_tool_loop(record: TrajectoryRecord) -> list[Finding]:
    findings: list[Finding] = []
    calls = list(record.tool_calls)
    index = 0
    while index < len(calls):
        call = calls[index]
        if not _qualifies_for_loop(call):
            index += 1
            continue
        signature = call.signature
        count = 1
        next_index = index + 1
        while next_index < len(calls):
            later = calls[next_index]
            if not _qualifies_for_loop(later) or later.signature != signature:
                break
            count += 1
            next_index += 1
        if count >= REPEATED_CALL_THRESHOLD:
            findings.append(
                _finding(
                    "repeated-tool-loop",
                    message=(f"the same call was repeated {count} times with identical arguments"),
                    evidence=[f"signature={signature!r}"],
                )
            )
        index = next_index if next_index > index + 1 else index + 1
    return findings


def _unresolved_failure(record: TrajectoryRecord) -> list[Finding]:
    """The call succeeded; the thing it ran failed, and never later passed."""
    findings: list[Finding] = []
    for call in record.tool_calls:
        if call.outcome_ok is not False:
            continue
        later_pass = any(
            other.signature == call.signature
            and other.sequence > call.sequence
            and other.outcome_ok is True
            for other in record.tool_calls
        )
        if later_pass:
            continue
        findings.append(
            _finding(
                "unresolved-failure",
                message=f"{call.command or call.tool} reported failure and never passed",
                evidence=[f"unresolved_errors={record.unresolved_errors!r}"],
            )
        )
    return findings


def _suspicious_broad_edit(record: TrajectoryRecord) -> list[Finding]:
    count = len(record.files_modified)
    if count < BROAD_EDIT_FILE_THRESHOLD:
        return []
    return [
        _finding(
            "suspicious-broad-edit",
            message=f"{count} files were modified in one run",
            evidence=[f"threshold={BROAD_EDIT_FILE_THRESHOLD}"],
        )
    ]


def _read_between(calls: list[ToolCallRecord], lower: int, upper: int) -> bool:
    """True when any read-intent call sits strictly between two sequences."""
    return any(c.intent == "read" and lower < c.sequence < upper for c in calls)


def _stale_assumption_after_failure(record: TrajectoryRecord) -> list[Finding]:
    """An identical retry with nothing read in between assumes the cause moved."""
    findings: list[Finding] = []
    calls = list(record.tool_calls)
    for index, call in enumerate(calls):
        if call.ok:
            continue
        if call.failure_class in {"policy", "refused"}:
            # A refusal's cause never moves — the error already names the
            # redirect, so an identical retry is a loop (Minor past the
            # threshold), not a stale assumption (#1073).
            continue
        for later in calls[index + 1 :]:
            if later.signature != call.signature or later.ok:
                continue
            if _read_between(calls, call.sequence, later.sequence):
                break
            findings.append(
                _finding(
                    "stale-assumption-after-failure",
                    message=(
                        f"{call.tool} was retried with identical arguments after failing, "
                        "with nothing read in between"
                    ),
                    evidence=[f"signature={call.signature!r}"],
                )
            )
            break
    return findings


def _missing_completion_signal(
    record: TrajectoryRecord,
    *,
    in_flight_tool: str | None = None,
) -> list[Finding]:
    # An empty record is a driver mergeCraft did not mediate, not an abandoned
    # run — firing here would flag every such execution.
    if not record.tool_calls:
        return []
    if record.completion_claims:
        return []
    if in_flight_tool is not None:
        # The run record is rendered *inside* the terminal tool call, before
        # ``mcp/rpc.py`` appends that call to the trajectory — so a compliant
        # agent publishing right now reads as never signalling completion
        # (#1074). The in-flight call is the signal.
        from mergecraft.evidence.trajectory import classify_tool_intent

        if classify_tool_intent(in_flight_tool, None) == "complete":
            return []
    return [
        _finding(
            "missing-completion-signal",
            message="the run performed work and never signalled completion",
            evidence=[f"tool_calls={len(record.tool_calls)}"],
        )
    ]


_CHECK_FUNCTIONS = (
    _ignored_tool_error,
    _no_post_edit_verification,
    _repeated_tool_loop,
    _unresolved_failure,
    _suspicious_broad_edit,
    _stale_assumption_after_failure,
)


def audit_trajectory(
    record: TrajectoryRecord,
    *,
    diff_text: str | None = None,
    diff_path: str | None = None,
    in_flight_tool: str | None = None,
    scope_record: TrajectoryRecord | None = None,
) -> list[Finding]:
    """Run every trajectory check over ``record`` and return the findings.

    Pure: no I/O, no logging, no module state, no clock. The same record always
    yields the same findings, which is what lets a promoted eval case replay a
    trajectory verdict deterministically.

    When ``diff_text`` is supplied, ``changed-unread-file`` reports unread
    added-line ranges instead of whole files. ``diff_path`` lets a read of the
    diff file itself count as coverage. Both default to ``None``, preserving
    the file-level behaviour for records with no materialised diff.

    ``in_flight_tool`` names the tool call the record is being rendered inside
    of, when known (#1074): the terminal ``create_pull_request_review`` call is
    appended to the trajectory only after it returns, so without the name the
    audit would miss the completion signal being sent *right now*.

    ``scope_record`` limits current read/completion proof to the latest checkout,
    while errors, writes and unsafe retries remain audited over the complete record.

    The eight evaluators encode required/forbidden actions and end-state rules
    documented in ``evals/trajectories/constraints-v1.json`` for scoring and CI
    reporting.  Global tool-call order is not fixed; only explicit pairwise
    constraints (for example verify after the last edit) are ordering-sensitive.

    Returns findings in check order. An empty list means every check was either
    satisfied or had no evidence to judge on — the two are deliberately
    indistinguishable to the caller, because both mean "nothing to report".
    """
    findings: list[Finding] = []
    scope = scope_record if scope_record is not None else record
    if diff_text:
        findings.extend(_changed_unread_lines(scope, diff_text=diff_text, diff_path=diff_path))
    else:
        findings.extend(_changed_unread_file(scope))
    for check in _CHECK_FUNCTIONS:
        findings.extend(check(scope if check is _no_post_edit_verification else record))
    findings.extend(_missing_completion_signal(scope, in_flight_tool=in_flight_tool))
    return findings


class TrajectoryPlacement(BaseModel):
    """How trajectory findings were placed alongside code findings (W8.3)."""

    model_config = ConfigDict(extra="forbid", arbitrary_types_allowed=True)

    inline: list[Finding]
    body: list[Finding]


def place_trajectory_findings(
    code_findings: list[Finding],
    trajectory_findings: list[Finding],
    *,
    inline_budget: int,
) -> TrajectoryPlacement:
    """Give code findings every inline slot first; trajectory takes leftovers.

    A trajectory finding is a claim about *process*, and a reviewer reading a
    diff wants the defect in their code before an observation about how it was
    produced. So the budget is spent on code findings first and trajectory
    findings only occupy slots nothing else wanted; the rest go to the body,
    where they are still reported and still reach the packet.

    Pure: it partitions the inputs and never mutates them.
    """
    inline = list(code_findings[:inline_budget])
    remaining = max(inline_budget - len(inline), 0)
    inline.extend(trajectory_findings[:remaining])
    placed = {id(item) for item in inline}
    body = [item for item in code_findings if id(item) not in placed]
    body.extend(item for item in trajectory_findings if id(item) not in placed)
    return TrajectoryPlacement(inline=inline, body=body)
