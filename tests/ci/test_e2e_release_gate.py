"""W2 — E2E reusable workflow must gate ``build-images`` (R-F1).

YAML-parse contracts only: these tests do not require a live GitHub Actions run.
W2 landed the ``workflow_call`` + ``e2e-gate`` graph; these are real passes.
SHA-pin assertions must stay green if a tag pin sneaks in.
"""

from __future__ import annotations

from typing import Any, cast

import pytest

from tests.ci.workflow_support import (
    as_list,
    assert_third_party_uses_sha_pinned,
    job,
    load_workflow,
    workflow_on,
)


def test_e2e_yml_on_includes_workflow_call() -> None:
    """D4 — ``e2e.yml`` is reusable; ``on:`` includes ``workflow_call``."""
    on_block = workflow_on(load_workflow("e2e.yml"))
    assert isinstance(on_block, dict), f"e2e.yml on: is not a mapping: {on_block!r}"
    assert "workflow_call" in on_block, "e2e.yml on: is missing workflow_call (D4)"
    for trigger in ("schedule", "workflow_dispatch"):
        assert trigger in on_block, f"e2e.yml dropped existing trigger {trigger!r}"


def test_ci_cd_has_e2e_gate_job() -> None:
    """Independent E2E and verify gates overlap before image publication."""
    gate = job(load_workflow("ci-cd.yml"), "e2e-gate")
    assert not as_list(gate.get("needs"))
    uses = gate.get("uses")
    assert uses == "./.github/workflows/e2e.yml", f"e2e-gate uses: {uses!r}"


def test_required_e2e_gate_has_no_live_provider_credentials() -> None:
    """The release gate uses fake providers and never inherits live provider keys."""
    gate = job(load_workflow("ci-cd.yml"), "e2e-gate")
    assert "secrets" not in gate
    assert gate["with"] == {"required-security": True}


def test_build_images_needs_e2e_gate() -> None:
    """D5 — an unproven SHA must not produce a pushed digest."""
    needs = as_list(job(load_workflow("ci-cd.yml"), "build-images").get("needs"))
    assert "e2e-gate" in needs, f"build-images.needs missing e2e-gate: {needs}"
    assert "verify" in needs, f"build-images.needs dropped verify: {needs}"


def test_removing_e2e_gate_from_build_images_needs_fails() -> None:
    """Guard-deletion: dropping ``e2e-gate`` from ``build-images.needs`` fails this test."""
    needs = as_list(job(load_workflow("ci-cd.yml"), "build-images").get("needs"))
    assert "e2e-gate" in needs, "e2e-gate was removed from build-images.needs (R-F1 regression)"


def test_build_dist_does_not_need_e2e_gate() -> None:
    """D11 — sdist/wheel is not gated on Action-image E2E."""
    dist = job(load_workflow("ci-cd.yml"), "build-dist")
    needs = as_list(dist.get("needs"))
    assert "e2e-gate" not in needs, f"build-dist must not need e2e-gate (D11): {needs}"
    assert "verify" in needs, f"build-dist.needs should remain verify: {needs}"


@pytest.mark.parametrize("workflow", ["e2e.yml", "ci-cd.yml"])
def test_touched_workflows_third_party_uses_are_sha_pinned(workflow: str) -> None:
    """Convention 2 — every third-party ``uses:`` stays 40-hex SHA-pinned."""
    assert_third_party_uses_sha_pinned(workflow)


def _condition(expression: str, context: dict[str, object]) -> bool:
    """Interpret the small Actions expression subset used by these release jobs.

    No Python eval: unsupported syntax fails the test instead of becoming true.
    """
    import re

    text = expression.removeprefix("${{").removesuffix("}}").strip()
    token_re = re.compile(r"\s*(\|\||&&|==|!=|!|\(|\)|,|'[^']*'|[A-Za-z_][A-Za-z0-9_.-]*)")
    tokens: list[str] = []
    while text:
        match = token_re.match(text)
        if match is None:
            raise AssertionError(f"unsupported release expression: {text!r}")
        tokens.append(match[1])
        text = text[match.end() :]
    index = 0

    def atom() -> object:
        nonlocal index
        token = tokens[index]
        index += 1
        if token == "!":
            return not atom()
        if token == "(":
            result = disjunction()
            assert tokens[index] == ")"  # honesty: allow expression parser shape
            index += 1
            return result
        if token == "startsWith":
            assert tokens[index] == "("  # honesty: allow expression parser shape
            index += 1
            value = atom()
            assert tokens[index] == ","  # honesty: allow expression parser shape
            index += 1
            prefix = atom()
            assert tokens[index] == ")"  # honesty: allow expression parser shape
            index += 1
            return str(value).startswith(str(prefix))
        if token == "cancelled":
            assert tokens[index] == "("  # honesty: allow expression parser shape
            index += 1
            assert tokens[index] == ")"  # honesty: allow expression parser shape
            index += 1
            return bool(context.get("cancelled", False))
        if token == "contains":
            assert tokens[index] == "("  # honesty: allow expression parser shape
            index += 1
            haystack = atom()
            assert tokens[index] == ","  # honesty: allow expression parser shape
            index += 1
            needle = atom()
            assert tokens[index] == ")"  # honesty: allow expression parser shape
            index += 1
            return cast("Any", needle) in cast("Any", haystack)
        if token == "fromJSON":
            assert tokens[index] == "("  # honesty: allow expression parser shape
            index += 1
            value = atom()
            assert tokens[index] == ")"  # honesty: allow expression parser shape
            index += 1
            import json

            return json.loads(str(value))
        if token.startswith("'"):
            return token[1:-1]
        if token in ("true", "false"):
            return token == "true"
        assert token in context, f"unrecognized release expression identifier {token}"
        return context[token]

    def equality() -> object:
        nonlocal index
        left = atom()
        if index < len(tokens) and tokens[index] in ("==", "!="):
            op = tokens[index]
            index += 1
            right = atom()
            return left == right if op == "==" else left != right
        return left

    def conjunction() -> bool:
        nonlocal index
        result = bool(equality())
        while index < len(tokens) and tokens[index] == "&&":
            index += 1
            right = bool(equality())
            result = result and right
        return result

    def disjunction() -> bool:
        nonlocal index
        result = conjunction()
        while index < len(tokens) and tokens[index] == "||":
            index += 1
            right = conjunction()
            result = result or right
        return result

    result = disjunction()
    assert index == len(tokens)
    return result


@pytest.mark.parametrize("event", ["push", "workflow_dispatch", "pull_request"])
@pytest.mark.parametrize(
    "ref",
    [
        "refs/heads/main",
        "refs/heads/pre-0.0.1",
        "refs/heads/release/1.0",
        "refs/tags/v1.0",
        "refs/heads/feature",
        "refs/pull/42/merge",
    ],
)
def test_release_graph_executes_required_e2e_for_allowed_events(event: str, ref: str) -> None:
    """Evaluate actual workflow predicates with the caller's event retained."""
    ci = load_workflow("ci-cd.yml")
    gate = job(ci, "e2e-gate")
    context: dict[str, object] = {
        "github.event_name": event,
        "github.ref": ref,
        "github.event.workflow_run.event": "",
        "github.event.workflow_run.head_branch": "",
        "github.event.workflow_run.conclusion": "",
        "cancelled": False,
        "inputs.required-security": gate["with"]["required-security"],
        "needs.verify.result": "success",
        "needs.e2e-gate.result": "success",
    }
    # The release gate itself runs on a tag or a dispatch, never on a branch push.
    assert _condition(gate["if"], context) == (
        event == "workflow_dispatch" or ref.startswith("refs/tags/")
    )
    e2e = job(load_workflow("e2e.yml"), "e2e-pr")
    assert _condition(e2e["if"], context)
    build = job(ci, "build-images")
    expected = event in ("push", "workflow_dispatch") and ref in (
        "refs/heads/main",
        "refs/heads/pre-0.0.1",
        "refs/heads/release/1.0",
        "refs/tags/v1.0",
    )
    # A branch push may carry e2e-gate as skipped: ci.yml's required action-e2e
    # is inside the ci.yml result `verify` waited for.
    context["needs.e2e-gate.result"] = "skipped"
    assert _condition(build["if"], context) == expected
    assert not _condition(job(load_workflow("e2e.yml"), "e2e-nightly")["if"], context)


_RELEASE_JOBS: tuple[str, ...] = (
    "verify",
    "e2e-gate",
    "build-images",
    "sbom-scan",
    "sign-attest",
    "verify-images",
    "publish-canonical",
    "promote",
)
_PUBLISHING_JOBS = _RELEASE_JOBS[3:]


def _event_context(event: str, ref: str) -> dict[str, object]:
    """The `github` values Actions supplies; `workflow_run` follows a green push to main."""
    after_ci = event == "workflow_run"
    return {
        "github.event_name": event,
        "github.ref": ref,
        "github.event.workflow_run.event": "push" if after_ci else "",
        "github.event.workflow_run.head_branch": "main" if after_ci else "",
        "github.event.workflow_run.conclusion": "success" if after_ci else "",
        "cancelled": False,
    }


def _job_runs(name: str, context: dict[str, object], results: dict[str, str]) -> bool:
    """Decide whether Actions starts *name*, given the results of every earlier job.

    A condition without a status function gets an implicit `success()`, which is
    false when any ancestor was skipped, not only a direct need.
    """
    ci = load_workflow("ci-cd.yml")
    expression = str(job(ci, name).get("if") or "")
    assert "always(" not in expression, (  # honesty: allow DAG invariant
        "publishing cannot bypass failed dependencies"
    )
    ancestors: set[str] = set()
    pending = as_list(job(ci, name).get("needs"))
    direct = set(pending)
    while pending:
        parent = pending.pop()
        if parent not in ancestors:
            ancestors.add(parent)
            pending.extend(as_list(job(ci, parent).get("needs")))
    # Only a direct need is readable through the `needs` context.
    scope = {**context, **{f"needs.{parent}.result": results[parent] for parent in direct}}
    eligible = _condition(expression, scope) if expression else True
    if any(marker in expression for marker in ("success(", "failure(", "cancelled(")):
        return eligible
    return eligible and all(results[parent] == "success" for parent in ancestors)


def _graph_outcome(*, failed_job: str, failure: str, event: str, ref: str) -> dict[str, str]:
    """Simulate the release jobs across the real `needs` DAG."""
    context = _event_context(event, ref)
    results: dict[str, str] = {}
    for name in _RELEASE_JOBS:
        if name == failed_job:
            results[name] = failure
        else:
            results[name] = "success" if _job_runs(name, context, results) else "skipped"
    return results


@pytest.mark.parametrize("event", ["push", "workflow_run", "workflow_dispatch"])
@pytest.mark.parametrize("failure", ["failure", "cancelled", "skipped"])
@pytest.mark.parametrize(
    "failed_job",
    [
        "verify",
        "build-images",
        "sbom-scan",
        "sign-attest",
        "verify-images",
        "publish-canonical",
    ],
)
def test_release_graph_never_promotes_after_unsuccessful_prerequisite(
    failure: str, failed_job: str, event: str
) -> None:
    results = _graph_outcome(
        failed_job=failed_job,
        failure=failure,
        event=event,
        ref="refs/heads/main",
    )
    later = _RELEASE_JOBS[_RELEASE_JOBS.index(failed_job) + 1 :]
    assert {results[name] for name in later if name != "e2e-gate"} == {"skipped"}


@pytest.mark.parametrize(
    ("event", "ref"),
    [
        ("workflow_run", "refs/heads/main"),
        ("push", "refs/heads/pre-0.0.1"),
        ("push", "refs/heads/release/1.0"),
    ],
)
def test_a_skipped_e2e_gate_still_scans_signs_verifies_and_promotes(event: str, ref: str) -> None:
    """D5: these runs reuse ci.yml's Action E2E, so the release gate is skipped."""
    results = _graph_outcome(failed_job="(none)", failure="skipped", event=event, ref=ref)
    assert results.pop("e2e-gate") == "skipped"
    assert set(results.values()) == {"success"}, results


@pytest.mark.parametrize("name", _PUBLISHING_JOBS)
def test_each_publishing_job_requires_every_direct_need_to_succeed(name: str) -> None:
    context = _event_context("workflow_run", "refs/heads/main")
    passed = {**dict.fromkeys(_RELEASE_JOBS, "success"), "e2e-gate": "skipped"}
    assert _job_runs(name, context, passed)
    assert not _job_runs(name, {**context, "cancelled": True}, passed)
    needs = as_list(job(load_workflow("ci-cd.yml"), name).get("needs"))
    assert needs
    ran_anyway = [
        (need, result)
        for need in needs
        for result in ("failure", "cancelled", "skipped")
        if _job_runs(name, context, {**passed, need: result})
    ]
    assert ran_anyway == []


def test_promote_keeps_its_ref_allowlist() -> None:
    passed = dict.fromkeys(_RELEASE_JOBS, "success")
    allowed = {
        ref
        for ref in (
            "refs/heads/main",
            "refs/heads/pre-0.0.1",
            "refs/heads/release/1.0",
            "refs/tags/v1.0",
            "refs/heads/feature",
            "refs/heads/test",
            "refs/tags/nightly",
        )
        if _job_runs("promote", _event_context("workflow_dispatch", ref), passed)
    }
    assert allowed == {
        "refs/heads/main",
        "refs/heads/pre-0.0.1",
        "refs/heads/release/1.0",
        "refs/tags/v1.0",
    }


@pytest.mark.parametrize("failed_job", ["verify", "e2e-gate"])
def test_release_graph_blocks_a_tag_or_dispatch_without_a_passing_gate(
    failed_job: str,
) -> None:
    results = _graph_outcome(
        failed_job=failed_job,
        failure="failure",
        event="workflow_dispatch",
        ref="refs/heads/release/1.0",
    )
    assert results["build-images"] == "skipped"
    assert results["promote"] == "skipped"


def test_canonical_publication_serializes_both_images_after_verification() -> None:
    ci = load_workflow("ci-cd.yml")
    publication = job(ci, "publish-canonical")
    assert publication["concurrency"] == {
        "group": "image-source-${{ github.event.workflow_run.head_sha || github.sha }}",
        "cancel-in-progress": False,
    }
    assert "verify-images" in as_list(publication["needs"])
    assert any(
        step.get("run") == "make action-images-publish-canonical" for step in publication["steps"]
    )
    build = job(ci, "build-images")
    tags = [
        step["with"]["tags"]
        for step in build["steps"]
        if step.get("id") in {"build-slim", "build-analyzers"}
    ]
    assert len(tags) == 2
    assert all("staging-${{ github.run_id }}-${{ github.run_attempt }}-" in tag for tag in tags)


def test_deployment_candidate_gate_is_read_only_and_required_in_both_workflows() -> None:
    for filename, name in (("ci.yml", "deployment-candidate"), ("ci-cd.yml", "verify")):
        gate = job(load_workflow(filename), name)
        checked_values = list(gate["permissions"].values())
        assert checked_values
        assert all(value == "read" for value in checked_values)
        steps = [step for step in gate["steps"] if step.get("run") == "make action-candidate-check"]
        assert len(steps) == 1
        assert "if" not in steps[0]
        assert {"CANDIDATE_BASE", "CANDIDATE_HEAD"} <= steps[0]["env"].keys()
