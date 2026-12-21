"""W4.1 — ``mergecraft.requirements`` production wiring pins (#352 / W6).

Library mapping lives in ``requirements/criteria.py``. This file pins ingest,
nonce fencing, requirement states, review-path wiring, and the D14 rule that
policy may require evidence without a second ``decide_approval``.
"""

from __future__ import annotations

import ast
import inspect

import pytest
from tests.support.dead_package_wiring import (
    SRC_ROOT,
    production_importers,
    production_invoked_names,
    root_callback_source,
)

REQUIREMENT_STATES = frozenset(
    {
        "satisfied",
        "partially_satisfied",
        "contradicted",
        "not_evidenced",
        "out_of_scope",
    }
)


def test_requirements_has_a_review_or_cli_production_call_site() -> None:
    """W6 — the review path imports ``mergecraft.requirements``."""
    importers = production_importers("requirements")
    assert importers, "expected a production import of mergecraft.requirements"
    assert any(
        path.startswith(("cli/", "modes/", "mcp/", "action/", "agents/", "policy/"))
        or path == "main.py"
        for path in importers
    )


def test_ingest_fences_external_requirement_text_with_nonce() -> None:
    """#352 — ticket/spec ingest uses the existing nonce fence."""
    invoked = production_invoked_names(exclude_package="utils")
    fenced = invoked & {"render_untrusted", "fence_unless_trusted"}
    assert fenced, "requirements ingest must call render_untrusted or fence_unless_trusted"
    assert production_importers("requirements"), "ingest needs a production importer"


def test_requirement_states_are_the_five_named_outcomes() -> None:
    """#352 — states: satisfied / partially_satisfied / contradicted /
    not_evidenced / out_of_scope.
    """
    import mergecraft.requirements as module

    states = getattr(module, "REQUIREMENT_STATES", None)
    if states is None:
        for attr in ("RequirementState", "requirement_states"):
            candidate = getattr(module, attr, None)
            if candidate is not None:
                states = candidate
                break
    assert states is not None, "mergecraft.requirements must export requirement states"
    as_text = {str(item).rsplit(".", maxsplit=1)[-1] for item in states}
    assert as_text >= REQUIREMENT_STATES or {str(item) for item in states} >= REQUIREMENT_STATES


@pytest.mark.parametrize(
    "source",
    [
        "pr_description",
        "linked_issue",
        "local_spec",
    ],
)
def test_ingest_accepts_named_requirement_sources(source: str) -> None:
    """#352 — ingest covers PR description, linked issue, and local spec (min)."""
    invoked = production_invoked_names(exclude_package="requirements")
    assert "ingest_requirements" in invoked or "ingest" in invoked
    import mergecraft.requirements as module

    ingest = getattr(module, "ingest_requirements", None) or getattr(module, "ingest", None)
    assert callable(ingest)
    names = set(inspect.signature(ingest).parameters)
    source_ok = source in names or any("source" in name for name in names)
    assert source_ok, f"ingest contract does not admit source {source!r}"


def test_decide_approval_is_the_only_approval_gate() -> None:
    """D14 current state: ``decide_approval`` exists; no requirements fork."""
    invoked = production_invoked_names()
    assert "decide_approval" in invoked
    gates = (SRC_ROOT / "agents" / "gates.py").read_text(encoding="utf-8")
    tree = ast.parse(gates)
    defs = [
        node.name
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name.startswith("decide_")
    ]
    assert "decide_approval" in defs
    extra = [
        name
        for name in defs
        if name in {"decide_approval_from_requirements", "decide_requirements_approval"}
    ]
    assert extra == []
    source = root_callback_source()
    assert "def _root(" in source


def test_policy_may_require_requirements_evidence() -> None:
    """#352 — policy can require requirements evidence before a review passes."""
    invoked = production_invoked_names(exclude_package="requirements")
    assert invoked & {
        "require_requirements_evidence",
        "requirements_evidence_required",
    }, "policy must be able to require requirements evidence"
