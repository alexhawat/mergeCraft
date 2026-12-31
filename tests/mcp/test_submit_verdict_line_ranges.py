"""The verdict tool accepts every finding field its own schema advertises.

``submit_review_verdict`` advertised ``start_line`` and ``end_line`` while the
model behind it refused them as unknown fields, so a payload that followed the
schema was rejected and a finding could never be published over a range.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import pytest
from pydantic import ValidationError

from mergecraft.agents.verifier import AgentFinding
from mergecraft.findings.agent_adapter import agent_finding_to_finding, finding_to_agent_draft
from mergecraft.mcp.review_publish import _comments_from_submission_findings
from mergecraft.mcp.tool_call import argument_schema_error
from mergecraft.mcp.verdict import (
    SubmitReviewVerdictParams,
    _dispatch_row_as_agent_finding,
    submit_review_verdict_tool,
)

if TYPE_CHECKING:
    from mergecraft.mcp.context import ToolContext


def _item_schema() -> dict[str, Any]:
    # Building the tool only binds the context; nothing reads it until a call.
    tool = submit_review_verdict_tool(cast("ToolContext", SimpleNamespace()))
    return tool.input_schema["properties"]["findings"]["items"]


def _submit(finding: dict[str, Any]) -> AgentFinding:
    params = SubmitReviewVerdictParams.model_validate(
        {"verdict": "request_changes", "summary": "s", "findings": [finding]}
    )
    (accepted,) = params.findings
    assert isinstance(accepted, AgentFinding)
    return accepted


_BASE = {"path": "src/app.py", "body": "`user` may be None here.", "severity": "Major"}


def test_every_advertised_finding_field_is_accepted() -> None:
    schema = _item_schema()
    assert schema["additionalProperties"] is False
    sample: dict[str, Any] = {"line": 12, "start_line": 10, "end_line": 12, "fingerprint": "f" * 8}
    advertised = set(schema["properties"])
    assert advertised - set(_BASE) <= set(sample), "add a sample value for the new field"
    for name in sorted(advertised - set(_BASE)):
        _submit({**_BASE, name: sample[name]})
    _submit({**_BASE, **{name: sample[name] for name in advertised - set(_BASE)}})


def test_the_model_accepts_no_finding_field_the_schema_does_not_advertise() -> None:
    server_stamped = {"raised_by", "raised_by_model", "raised_by_models"}
    assert set(AgentFinding.model_fields) - server_stamped == set(_item_schema()["properties"])


@pytest.mark.parametrize(
    ("lines", "line", "start_line"),
    [
        ({"line": 12}, 12, None),
        ({"start_line": 10, "end_line": 12}, 12, 10),
        ({"line": 12, "start_line": 10}, 12, 10),
        ({"line": 12, "start_line": 10, "end_line": 12}, 12, 10),
        ({"end_line": 12}, 12, None),
        ({"start_line": 10}, 10, None),
        ({"start_line": 12, "end_line": 12}, 12, None),
        ({}, None, None),
    ],
)
def test_a_range_is_stored_in_one_form(
    lines: dict[str, int], line: int | None, start_line: int | None
) -> None:
    finding = _submit({**_BASE, **lines})
    assert (finding.line, finding.start_line, finding.end_line) == (line, start_line, None)


@pytest.mark.parametrize(
    "lines",
    [
        {"line": 12, "end_line": 14},
        {"start_line": 14, "end_line": 12},
        {"start_line": 14, "line": 12},
    ],
)
def test_a_contradictory_range_is_refused(lines: dict[str, int]) -> None:
    with pytest.raises(ValidationError):
        _submit({**_BASE, **lines})


def test_a_field_outside_the_schema_is_still_refused() -> None:
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        _submit({**_BASE, "suggestion": "return None"})


def test_a_range_is_published_as_a_multi_line_comment() -> None:
    submission = SimpleNamespace(findings=[_submit({**_BASE, "start_line": 10, "end_line": 12})])
    (comment,) = _comments_from_submission_findings(submission)
    assert comment["line"] == 12
    assert comment["start_line"] == 10


def test_a_single_line_finding_is_published_without_a_start_line() -> None:
    submission = SimpleNamespace(findings=[_submit({**_BASE, "line": 12})])
    (comment,) = _comments_from_submission_findings(submission)
    assert comment["line"] == 12
    assert "start_line" not in comment


def test_a_range_reaches_the_normalized_finding() -> None:
    finding = agent_finding_to_finding(
        _submit({**_BASE, "start_line": 10, "end_line": 12}), rule_id="agent:draft", lens=""
    )
    assert (finding.start_line, finding.end_line) == (10, 12)


def test_an_identical_range_in_another_spelling_is_the_same_submission() -> None:
    by_line = _submit({**_BASE, "line": 12, "start_line": 10})
    by_end = _submit({**_BASE, "start_line": 10, "end_line": 12})
    assert by_line.model_dump() == by_end.model_dump()
    assert by_line.identity() == by_end.identity()


def test_a_recorded_finding_can_be_submitted_again() -> None:
    """A stored finding is dumped with every field, null range bounds included."""
    for lines in ({"line": 12}, {"start_line": 10, "end_line": 12}):
        first = _submit({**_BASE, **lines})
        dumped = first.model_dump(
            mode="json", exclude={"raised_by", "raised_by_model", "raised_by_models"}
        )
        assert _submit(dumped).model_dump() == first.model_dump()


def test_a_recorded_finding_passes_the_schema_check_of_a_real_call() -> None:
    """The server validates arguments against the schema before the model sees them."""
    tool = submit_review_verdict_tool(cast("ToolContext", SimpleNamespace()))
    for lines in ({"line": 12}, {"start_line": 10, "end_line": 12}):
        dumped = _submit({**_BASE, **lines}).model_dump(
            mode="json", exclude={"raised_by", "raised_by_model", "raised_by_models"}
        )
        assert None in (dumped["start_line"], dumped["end_line"])
        arguments = {"verdict": "request_changes", "summary": "s", "findings": [dumped]}
        assert argument_schema_error(tool, arguments, {}) is None


@pytest.mark.parametrize("lines", [{"line": 12}, {"line": 12, "start_line": 10}])
def test_a_range_survives_the_normalized_finding_and_back(lines: dict[str, int]) -> None:
    draft = _submit({**_BASE, **lines})
    finding = agent_finding_to_finding(draft, rule_id="agent:draft", lens="")
    folded = _dispatch_row_as_agent_finding(finding.model_dump(mode="json"))
    assert folded is not None
    for back in (finding_to_agent_draft(finding), folded):
        assert (back.line, back.start_line) == (draft.line, draft.start_line)


def test_a_null_line_is_still_refused() -> None:
    with pytest.raises(ValidationError, match="line must be an integer"):
        _submit({**_BASE, "line": None, "start_line": 3})
