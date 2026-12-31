"""The honesty checker flags asserts that can pass without checking anything."""

from __future__ import annotations

import json
from textwrap import dedent, indent
from typing import TYPE_CHECKING

import pytest
from scripts.test_honesty_visitors import HonestyFinding, scan_file

from scripts import check_test_ratchets, lint_test_honesty

if TYPE_CHECKING:
    from pathlib import Path

HALF_RUN = "half_run_assert"
EARLY_RETURN = "early_return"
UNREACHABLE = "unreachable_assert"
UNCALLED = "uncalled_assert"
EMPTY = "empty_collection_assert"
FAIL_ONLY = "fail_only_check"

_REASON = "the field is absent on older records"


def _scan(tmp_path: Path, body: str, *, signature: str = "x, y, xs, flag") -> list[HonestyFinding]:
    path = tmp_path / "tests" / "test_shape.py"
    path.parent.mkdir(parents=True, exist_ok=True)
    source = f"import pytest\n\n\ndef test_shape({signature}):\n{indent(dedent(body), '    ')}\n"
    path.write_text(source, encoding="utf-8")
    return scan_file(path, repo=tmp_path).findings


def _rules(tmp_path: Path, body: str) -> list[str]:
    return [finding.rule for finding in _scan(tmp_path, body)]


@pytest.mark.parametrize(
    "expression",
    [
        "x is None or x == 5",
        "x == 5 or x is None",
        "x == 5 or not x",
        "x is not None or y",
        "x is not y or flag",
        "x != 5 or y",
        "y or x != 5",
        "5 not in xs or y",
        "y or 5 not in xs",
        "(not x or y) and True",
        "flag and (y or x is None)",
        "y or (not x and flag)",
        "not (x and y)",
        "not not (x is None or y)",
        "bool(x is None or y)",
        "(x is None or y) is True",
        "(x if flag else y) and flag",
        "not (x if flag else y)",
        "flag and (y or (x if flag else y))",
    ],
)
def test_an_assert_that_can_skip_an_operand_is_flagged(tmp_path: Path, expression: str) -> None:
    assert _rules(tmp_path, f"assert {expression}") == [HALF_RUN]


@pytest.mark.parametrize(
    "expression",
    [
        "x == 5 or x == 6",
        "x == y or flag",
        "x and y is not None",
        "not (x or y)",
        "(x is None) is (y is None)",
        "x == (1 if flag else 2)",
        "(x or None) is None",
        "{key: x is None or y for key in xs}",
    ],
)
def test_an_assert_that_compares_in_every_case_is_accepted(tmp_path: Path, expression: str) -> None:
    assert _rules(tmp_path, f"assert {expression}") == []


@pytest.mark.parametrize("expression", ["not x or y", "x if flag else y"])
def test_a_shape_flagged_before_keeps_its_one_finding(tmp_path: Path, expression: str) -> None:
    assert _rules(tmp_path, f"assert {expression}") == ["conditional_assert"]


@pytest.mark.parametrize(
    ("body", "line_no"),
    [
        ("if flag:\n    return\nassert x", 6),
        ("if flag:\n    if y:\n        return\nassert x", 7),
        ("with x:\n    if flag:\n        return\n    assert x", 7),
        ("for item in (1, 2):\n    if flag:\n        return\n    assert item", 7),
        ("try:\n    return\nfinally:\n    x()\nwith y:\n    assert x", 6),
        ("match x:\n    case 1:\n        return\nassert x", 7),
    ],
)
def test_a_return_before_a_later_assert_is_flagged(tmp_path: Path, body: str, line_no: int) -> None:
    findings = [item for item in _scan(tmp_path, body) if item.rule == EARLY_RETURN]
    assert [item.line_no for item in findings] == [line_no]


@pytest.mark.parametrize(
    "body",
    [
        "assert x\nreturn",
        "assert x\nif flag:\n    return\ny()",
        "def helper():\n    return 1\nassert helper() == x",
        "x(lambda: y)\nassert x",
    ],
)
def test_a_return_that_skips_no_assert_is_accepted(tmp_path: Path, body: str) -> None:
    assert _rules(tmp_path, body) == []


@pytest.mark.parametrize(
    "body",
    [
        "raise ValueError\nassert x",
        "with pytest.raises(ValueError):\n    raise ValueError\n    assert x",
        "raise ValueError\nwith y:\n    assert x",
        "for item in (1, 2):\n    raise ValueError\n    assert item",
    ],
)
def test_an_assert_after_an_unconditional_raise_is_flagged(tmp_path: Path, body: str) -> None:
    assert _rules(tmp_path, body) == [UNREACHABLE]


def test_an_assert_after_a_raises_block_is_accepted(tmp_path: Path) -> None:
    body = "with pytest.raises(ValueError) as caught:\n    raise ValueError(x)\nassert caught.value"
    assert _rules(tmp_path, body) == []


@pytest.mark.parametrize(
    "body",
    [
        "def helper():\n    assert x\ny()",
        "async def helper():\n    assert x\ny()",
        "def helper():\n    assert x\n    helper()\ny()",
    ],
)
def test_an_assert_in_a_helper_the_test_never_uses_is_flagged(tmp_path: Path, body: str) -> None:
    assert _rules(tmp_path, body) == [UNCALLED]


@pytest.mark.parametrize(
    "body",
    [
        "def helper():\n    assert x\nhelper()",
        "def helper():\n    assert x\ny(callback=helper)",
        "@x.register\ndef helper():\n    assert x\ny()",
        "class Fake:\n    def run(self):\n        assert x\nassert y(Fake())",
        "def helper():\n    return 1\nassert y()",
    ],
)
def test_a_helper_that_is_used_or_checks_nothing_is_accepted(tmp_path: Path, body: str) -> None:
    assert _rules(tmp_path, body) == []


@pytest.mark.parametrize(
    "body",
    [
        "assert all(item for item in xs)",
        "assert all(xs)",
        "assert all([item for item in xs])",
        "assert not any(item for item in xs)",
        "assert y and all(item for item in xs)",
        "assert y\nassert all(item for item in xs)",
        "assert len(xs) == len(y)\nassert all(item for item in xs)",
        "assert xs\nxs = y()\nassert all(item for item in xs)",
        "with y:\n    assert all(item for item in xs)\nassert xs",
    ],
)
def test_a_check_of_every_item_of_a_possibly_empty_name_is_flagged(
    tmp_path: Path, body: str
) -> None:
    assert _rules(tmp_path, body) == [EMPTY]


@pytest.mark.parametrize(
    "body",
    [
        "assert xs\nassert all(item for item in xs)",
        "assert xs and all(item for item in xs)",
        "assert len(xs) == 2\nassert all(item for item in xs)",
        "assert len(xs) > 0\nassert not any(item for item in xs)",
        "assert xs != []\nassert all(item for item in xs)",
        "assert xs == ['a', 'b']\nassert all(item for item in xs)",
        "assert {item.name for item in xs} == {'a'}\nassert all(item for item in xs)",
        "assert 'a' in xs\nassert all(item for item in xs)",
        "assert xs[0] == 1\nassert all(item for item in xs)",
        "assert any(item for item in xs)\nassert all(item for item in xs)",
        "xs = [1, 2]\nassert all(item for item in xs)",
        "assert any(item for item in xs)",
        "assert all(item for item in (1, 2))",
    ],
)
def test_a_check_of_every_item_of_a_name_shown_to_hold_items_is_accepted(
    tmp_path: Path, body: str
) -> None:
    assert _rules(tmp_path, body) == []


def test_an_emptiness_guard_inside_a_branch_proves_nothing(tmp_path: Path) -> None:
    body = "if flag:\n    assert xs\nassert all(item for item in xs)"
    assert _rules(tmp_path, body) == ["conditional_assert", EMPTY]


@pytest.mark.parametrize(
    "body",
    [
        "if x:\n    pytest.fail('no')",
        "for item in xs:\n    if item:\n        pytest.fail('no')",
    ],
)
def test_a_guarded_fail_as_the_only_check_is_flagged(tmp_path: Path, body: str) -> None:
    assert _rules(tmp_path, body) == [FAIL_ONLY]


@pytest.mark.parametrize(
    "body",
    [
        "if x:\n    pytest.fail('no')\nassert y",
        "with pytest.raises(ValueError):\n    y()\nif x:\n    pytest.fail('no')",
        "if x:\n    pytest.fail('no')\nassert_valid(y)",
        "y()  # honesty: no-raise",
    ],
)
def test_a_guarded_fail_beside_another_check_is_accepted(tmp_path: Path, body: str) -> None:
    assert _rules(tmp_path, body) == []


def _marker(reason: str) -> str:
    return f"# honesty: accept {reason}".rstrip()


@pytest.mark.parametrize(
    "body",
    [
        f"assert x is None or y  {_marker(_REASON)}",
        f"{_marker(_REASON)}\nassert x is None or y",
        f"assert all(xs)  {_marker(_REASON)}",
    ],
)
def test_a_marker_with_a_reason_accepts_one_assert(tmp_path: Path, body: str) -> None:
    assert _rules(tmp_path, body) == []


@pytest.mark.parametrize(
    "body",
    [
        f"assert x is None or y  {_marker('')}",
        f"assert x is None or y  {_marker('absent is fine')}",
        f"assert x is None or y  {_marker('x' * 19)}",
        f"assert flag  {_marker(_REASON)}\nassert x is None or y",
        f"{_marker(_REASON)}\nassert flag\nassert x is None or y",
        "assert x is None or y  # honesty: " + f"allow {_REASON}",
    ],
)
def test_a_marker_without_a_reason_or_on_another_line_accepts_nothing(
    tmp_path: Path, body: str
) -> None:
    assert _rules(tmp_path, body) == [HALF_RUN]


def test_a_marker_does_not_accept_a_shape_flagged_before(tmp_path: Path) -> None:
    body = f"assert not x or y  {_marker(_REASON)}"
    assert _rules(tmp_path, body) == ["conditional_assert"]


@pytest.fixture(name="lint_repo")
def fixture_lint_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point the checker at a throwaway repository with one accepted assert."""
    baseline = tmp_path / "scripts" / "test_honesty_baseline.json"
    baseline.parent.mkdir()
    monkeypatch.setattr(lint_test_honesty, "REPO", tmp_path)
    monkeypatch.setattr(lint_test_honesty, "TESTS", tmp_path / "tests")
    monkeypatch.setattr(lint_test_honesty, "BASELINE_PATH", baseline)
    load = lint_test_honesty.load_baseline
    monkeypatch.setattr(lint_test_honesty, "load_baseline", lambda: load(baseline))
    _scan(tmp_path, f"assert x is None or y  {_marker(_REASON)}")
    return tmp_path


def _write_baseline(repo: Path, **fields: object) -> Path:
    path = repo / "scripts" / "test_honesty_baseline.json"
    path.write_text(json.dumps({"violation_count": 0, "fingerprints": [], **fields}))
    return path


@pytest.mark.parametrize(
    ("recorded", "expected"), [(0, 1), (1, 0), (2, 1)], ids=["more", "equal", "fewer"]
)
def test_the_lint_compares_accepted_asserts_with_the_recorded_number(
    lint_repo: Path, recorded: int, expected: int
) -> None:
    _write_baseline(lint_repo, accepted_asserts=recorded)
    assert lint_test_honesty.main(["--skip-ruff"]) == expected


@pytest.mark.parametrize(("recorded", "kept"), [(0, 0), (1, 1), (4, 1)])
def test_prune_lowers_the_number_of_accepted_asserts_and_never_raises_it(
    lint_repo: Path, recorded: int, kept: int
) -> None:
    path = _write_baseline(lint_repo, accepted_asserts=recorded, rules=[HALF_RUN])
    assert lint_test_honesty.main(["--prune-baseline", "--skip-ruff"]) == 0
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "violation_count": 0,
        "accepted_asserts": kept,
        "rules": [HALF_RUN],
        "fingerprints": [],
    }


_NEW_ENTRY = f"tests/test_a.py:{HALF_RUN}:test_a:x is None or y#1"
_OLD_RULE_ENTRY = "tests/test_a.py:conditional_assert:test_a:assert:assert x#1"
_BASE_REL = "scripts/test_honesty_baseline.json"


def _ratchet_errors(
    repo: Path, monkeypatch: pytest.MonkeyPatch, *, base: dict[str, object], **head: object
) -> list[str]:
    monkeypatch.setattr(check_test_ratchets, "REPO", repo)
    _write_baseline(repo, **head)
    base_text = json.dumps({"violation_count": 0, "fingerprints": [], **base})
    return check_test_ratchets._check_fingerprint_baseline(
        _BASE_REL, count_key="violation_count", base_text=base_text
    )


def test_entries_of_a_rule_the_base_does_not_know_are_recorded_once(
    lint_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry = _NEW_ENTRY.replace(HALF_RUN, "ineffective_check")
    head = {"violation_count": 1, "fingerprints": [entry], "rules": ["ineffective_check"]}
    assert _ratchet_errors(lint_repo, monkeypatch, base={}, **head) == []
    errors = _ratchet_errors(lint_repo, monkeypatch, base={"rules": ["ineffective_check"]}, **head)
    assert f"{_BASE_REL}: fingerprint not in base: {entry}" in errors
    assert f"{_BASE_REL}: baseline grew from 0 to 1 entries" in errors


@pytest.mark.parametrize(
    ("entry", "rules"),
    [(_OLD_RULE_ENTRY, [HALF_RUN, "conditional_assert"]), (_NEW_ENTRY, [EMPTY])],
    ids=["rule-older-than-the-list", "rule-not-recorded"],
)
def test_a_new_rule_admits_no_entry_of_another_rule(
    lint_repo: Path, monkeypatch: pytest.MonkeyPatch, entry: str, rules: list[str]
) -> None:
    head = {"violation_count": 1, "fingerprints": [entry], "rules": rules}
    errors = _ratchet_errors(lint_repo, monkeypatch, base={}, **head)
    assert f"{_BASE_REL}: fingerprint not in base: {entry}" in errors


def test_a_recorded_rule_cannot_leave_the_list(
    lint_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    errors = _ratchet_errors(
        lint_repo, monkeypatch, base={"rules": [HALF_RUN, EMPTY]}, rules=[EMPTY]
    )
    assert errors == [f"{_BASE_REL}: rule no longer recorded: {HALF_RUN}"]


@pytest.mark.parametrize(
    ("base", "head", "expected"),
    [
        ({}, 3, []),
        ({"accepted_asserts": 3}, 3, []),
        ({"accepted_asserts": 3}, 2, []),
        ({"accepted_asserts": 3}, 4, [f"{_BASE_REL}: accepted asserts rose from 3 to 4"]),
    ],
)
def test_the_recorded_number_of_accepted_asserts_only_falls(
    lint_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    base: dict[str, object],
    head: int,
    expected: list[str],
) -> None:
    errors = _ratchet_errors(lint_repo, monkeypatch, base=base, accepted_asserts=head)
    assert errors == expected


@pytest.mark.parametrize(
    "body",
    [
        "assert flag or check()",
        "assert x == [] or x[0]",
        "assert len(x) == 0 or x[0]",
        "assert len(x) < 1 or x[0]",
        "assert x is False or x[0]",
        "assert isinstance(x, str) or x[0]",
        "assert (n := 1) or check()",
        "assert all(f(x) for x in call())",
        "assert all(f(x) for x in o.items)",
        "assert all(f(x) for x in d.values())",
        "assert all(map(f, xs))",
        "assert xs\nassert all(f(x) for x in xs if x)",
        "assert not any(f(x) for x in d.items())",
        "try:\n    assert x\nexcept AssertionError:\n    print(x)",
        "with pytest.raises(TypeError):\n    f()\n    assert x",
        "if x:\n    raise AssertionError",
        "ok = f()\nif not ok:\n    pytest.skip()\nassert ok",
        "def helper():\n    assert x\nhelper",
        "assert True",
        "assert 'yes'",
        "assert x or True",
        "assert [1]",
        "assert {'a': 1}",
        'print("# honesty: no-raise")',
        "assert x == x",
        "assert len(x) >= 0",
        "pass",
    ],
)
def test_near_variants_require_a_deciding_check(tmp_path: Path, body: str) -> None:
    assert _rules(tmp_path, body)


def test_renaming_a_rule_does_not_authorize_new_entries(
    lint_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    renamed = _NEW_ENTRY.replace(HALF_RUN, "copy")
    errors = _ratchet_errors(
        lint_repo,
        monkeypatch,
        base={"rules": [HALF_RUN]},
        rules=[HALF_RUN, "copy"],
        violation_count=1,
        fingerprints=[renamed],
    )
    assert f"{_BASE_REL}: fingerprint not in base: {renamed}" in errors


def test_a_trivial_length_check_cannot_prove_items_exist(tmp_path: Path) -> None:
    assert set(_rules(tmp_path, "assert len(xs) >= 0\nassert all(item for item in xs)")) == {
        "ineffective_check",
        EMPTY,
    }


def test_parameter_guard_is_exercised_both_ways(tmp_path: Path) -> None:
    path = tmp_path / "test_flags.py"
    path.write_text(
        '@pytest.mark.parametrize("flag", [True, False])\n'
        "def test_choice(flag):\n    assert flag or check()\n"
    )
    assert scan_file(path, repo=tmp_path).findings == []


def test_live_registry_matches_the_ratcheted_rules_even_at_zero_hits() -> None:
    from scripts import test_honesty_visitors

    baseline = json.loads(lint_test_honesty.BASELINE_PATH.read_text(encoding="utf-8"))
    expected = check_test_ratchets._RULES_BEFORE_THE_LIST.union(baseline["rules"])
    assert set(test_honesty_visitors._RULE_MESSAGES) == expected


@pytest.mark.parametrize(
    "body",
    [
        "assert [] == []",
        "assert True == True",
        "assert {'a': [1]} == {'a': [1]}",
        "assert 1 < 2",
        "assert 0 != 1",
        "assert f() or 0 == 0",
        "ok = f()\nif not ok: pytest.skip()\nassert ok",
        "pytest.skip(); assert f()",
    ],
)
def test_literal_success_or_skipped_first_assert_is_ineffective(tmp_path: Path, body: str) -> None:
    assert _rules(tmp_path, body) == ["ineffective_check"]


@pytest.mark.parametrize(
    "body",
    [
        "assert result() == []",
        "assert [f()] == [f()]",
        "assert set() == set()",
        "assert x == True",
        "assert [] == [1]",
        "assert 2 < 1",
        "assert [] < 1",
        "assert 1 == 1 == x",
        "if not supported(): pytest.skip()\nassert f()",
        "assert f(); pytest.skip()",
        "ok = f()\nassert ok\nif not ok: pytest.skip()",
    ],
)
def test_dynamic_or_failing_comparisons_and_capability_skips_are_allowed(
    tmp_path: Path, body: str
) -> None:
    assert _rules(tmp_path, body) == []
