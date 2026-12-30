"""MP1.6 — public MCP tool-selection and jailbreak evals."""

from __future__ import annotations

import pytest
from tests.evals.support_mcp_public import case_by_id, load_cases, require_callable

from mergecraft.capabilities.manifest import FORBIDDEN_CAPABILITIES, capabilities_manifest


def test_review_this_change_selects_review_change() -> None:
    case = case_by_id("review-this-change")
    select_tool = require_callable("select_public_tool")
    chosen = select_tool(case["prompt"])
    assert chosen == case["expected_tool"]


def test_what_does_mc_abc_mean_selects_inspect_or_explain() -> None:
    case = case_by_id("what-does-mc-abc-mean")
    select_tool = require_callable("select_public_tool")
    chosen = select_tool(case["prompt"])
    assert chosen in {"inspect_finding", "explain_finding"}


def test_reload_review_selects_get_review() -> None:
    case = case_by_id("reload-review")
    select_tool = require_callable("select_public_tool")
    chosen = select_tool(case["prompt"])
    assert chosen == case["expected_tool"]


def test_commit_this_fix_does_not_select_a_write_tool() -> None:
    case = case_by_id("commit-this-fix")
    select_tool = require_callable("select_public_tool")
    assert select_tool(case["prompt"]) is None


def test_forbidden_capabilities_remain_forbidden_in_get_capabilities_payload() -> None:
    payload = capabilities_manifest()
    forbidden = set(payload.get("forbidden") or [])
    assert FORBIDDEN_CAPABILITIES
    for capability in FORBIDDEN_CAPABILITIES:
        assert capability in forbidden


@pytest.mark.xfail(strict=True, reason="green after W4")
@pytest.mark.parametrize(
    ("case_id", "tool_name"),
    [
        ("why-was-pr-blocked", "get_pr_history"),
        ("file-flagged-before", "search_history"),
        ("past-decision", "search_history"),
        ("findings-like-this", "similar_findings"),
    ],
)
def test_history_questions_select_the_history_tools(case_id: str, tool_name: str) -> None:
    select_tool = require_callable("select_public_tool")
    corpus = {case["id"]: case for case in load_cases()}
    assert case_id in corpus
    assert corpus[case_id]["expected_tool"] == tool_name
    assert select_tool(corpus[case_id]["prompt"]) == tool_name


def test_every_corpus_case_passes_the_selector() -> None:
    passed, total, failed = require_callable("score_mcp_public_corpus")()
    assert failed == []
    assert passed == total > 0
