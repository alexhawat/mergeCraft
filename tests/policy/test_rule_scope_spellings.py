"""Rule scopes accept the directory spellings operators write.

The policy scope matcher is the shared repo-path glob: anchored at the root, ``*``
inside one segment, ``**`` across directories. A rule written ``/infra/**`` or
``infra/`` matched nothing and said nothing. Rule scopes now normalise those two
spellings; waivers deliberately do not, because widening a waiver relaxes the gate,
and a waiver that uses either spelling is named in the run log instead.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from loguru import logger

from mergecraft.analyzers.finding import Finding
from tests.support.policy_fixtures import exception, rule, write_policy

SCOPE_SPELLING_REASON = "green after W4"

_NOW = datetime(2030, 1, 1, tzinfo=UTC)
_PATH = "infra/main.tf"


def _rows(tmp_path: Path, *, changed_paths: list[str] | None = None) -> list[Finding]:
    from mergecraft.policy.review import evaluate_review_policy, load_repo_policy

    return evaluate_review_policy(
        load_repo_policy(tmp_path),
        changed_paths=changed_paths or [_PATH],
        org="acme",
        repo="demo",
        base_ref="main",
        exceptions_trusted=True,
        now=_NOW,
    )


def _rule_ids(rows: list[Finding]) -> list[str]:
    return [str(getattr(row, "rule_id", "")) for row in rows]


@pytest.mark.xfail(reason=SCOPE_SPELLING_REASON, strict=True)
@pytest.mark.parametrize(
    "pattern", ["/infra/**", "infra/"], ids=["leading-slash", "trailing-slash"]
)
def test_directory_style_rule_scope_fires(tmp_path: Path, pattern: str) -> None:
    write_policy(tmp_path, rules=[rule("infra-guarded", scope={"path": pattern})])

    rows = _rows(tmp_path)

    assert "infra-guarded" in _rule_ids(rows)


@pytest.mark.parametrize(
    "pattern",
    ["infra/**", "/infra/**", "infra/"],
    ids=["plain-double-star", "leading-slash", "trailing-slash"],
)
def test_a_plain_or_normalised_scope_never_widens(tmp_path: Path, pattern: str) -> None:
    """Normalising a scope spelling must not make it match a sibling directory."""
    write_policy(tmp_path, rules=[rule("infra-guarded", scope={"path": pattern})])

    rows = _rows(tmp_path, changed_paths=["services/main.tf"])

    assert rows == []


def test_the_plain_double_star_form_is_unchanged(tmp_path: Path) -> None:
    write_policy(tmp_path, rules=[rule("infra-guarded", scope={"path": "infra/**"})])

    assert "infra-guarded" in _rule_ids(_rows(tmp_path))


def test_a_narrow_single_star_still_reports_scope_narrowed(tmp_path: Path) -> None:
    """``*.tf`` keeps its existing narrowed-scope row; it is not silently widened."""
    write_policy(tmp_path, rules=[rule("terraform-owner", scope={"path": "*.tf"})])

    rows = _rows(tmp_path)

    assert _rule_ids(rows) == ["policy.scope_narrowed"]
    assert "terraform-owner" in str(getattr(rows[0], "message", ""))


@pytest.mark.xfail(reason=SCOPE_SPELLING_REASON, strict=True)
@pytest.mark.parametrize(
    "pattern", ["/infra/**", "infra/"], ids=["leading-slash", "trailing-slash"]
)
def test_a_waiver_with_a_directory_spelling_does_not_waive(tmp_path: Path, pattern: str) -> None:
    write_policy(
        tmp_path,
        rules=[rule("infra-guarded", scope={"path": "infra/**"})],
        exceptions=[exception(rule_id="infra-guarded", path=pattern)],
    )
    messages: list[str] = []
    sink = logger.add(lambda message: messages.append(str(message)), level="WARNING")
    try:
        rows = _rows(tmp_path)
    finally:
        logger.remove(sink)

    guarded = [row for row in rows if str(row.rule_id) == "infra-guarded"]
    assert len(guarded) == 1
    assert "waived by exception" not in str(guarded[0].message)
    assert any(pattern in message for message in messages), messages


def test_a_plain_waiver_still_waives(tmp_path: Path) -> None:
    """The counterpart guard: a correctly written waiver keeps suppressing its rule."""
    write_policy(
        tmp_path,
        rules=[rule("infra-guarded", scope={"path": "infra/**"})],
        exceptions=[exception(rule_id="infra-guarded", path="infra/**")],
    )

    waived = [row for row in _rows(tmp_path) if str(row.rule_id) == "infra-guarded"]
    assert len(waived) == 1
    assert "waived by exception" in str(waived[0].message)
    assert str(waived[0].severity) == "Trivial"
