"""AST visitors for ``lint_test_honesty`` — test-tree honesty rules."""

from __future__ import annotations

import ast
import hashlib
import io
import re
import sys
import tokenize
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

_SCRIPTS = Path(__file__).resolve().parent
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))
import test_honesty_shapes as shapes  # noqa: E402  # import after sys.path bootstrap

RULE_SLEEP_CONSTANT = "sleep_constant"
RULE_FLAKE_MARKER = "flake_marker"
RULE_RERUN_CONFIG = "rerun_config"
RULE_TIMEOUT_INFLATED = "timeout_inflated"
RULE_EXCEPT_SWALLOW = "except_swallow"
RULE_CONDITIONAL_ASSERT = "conditional_assert"
RULE_SELF_MOCK = "self_mock"
RULE_BROAD_RAISES = "broad_raises"
RULE_HALF_RUN = "half_run_assert"
RULE_EARLY_RETURN = "early_return"
RULE_UNREACHABLE = "unreachable_assert"
RULE_UNCALLED = "uncalled_assert"
RULE_EMPTY_COLLECTION = "empty_collection_assert"
RULE_WEAK = "ineffective_check"
RULE_COLLECTION = "unchecked_collection"
RULE_FAIL_ONLY = "fail_only_check"

# The marker below accepts one assert, so it covers only the rules that flag one.
_ACCEPTABLE_RULES = frozenset({RULE_HALF_RUN, RULE_EMPTY_COLLECTION})

FindingLevel = Literal["error", "warning"]

_DEFAULT_TIMEOUT_SECONDS = 180
_TIMEOUT_INFLATION_THRESHOLD = 180

# ``allow text-only`` exempts a test from the text-only count, never from these rules.
_HONESTY_ALLOW = re.compile(r"#\s*honesty:\s*allow\s+(?!text-only\b)(\S.+)$", re.IGNORECASE)

# ``accept`` keeps one assert whose absent case is the contract; the reason must say so.
_HONESTY_ACCEPT = re.compile(r"#\s*honesty:\s*accept\s+(\S.{19,})$", re.IGNORECASE)

_RULE_MESSAGES: dict[str, str] = {
    RULE_SLEEP_CONSTANT: (
        "remove fixed sleeps — await the event or poll the real signal instead of sleeping"
    ),
    RULE_FLAKE_MARKER: (
        "remove flake/rerun markers — fix the root cause instead of masking instability"
    ),
    RULE_RERUN_CONFIG: (
        "remove pytest-rerunfailures / reruns= configuration — fix flaky tests instead of retrying"
    ),
    RULE_TIMEOUT_INFLATED: (
        "lower the per-test timeout or speed up the test — do not raise timeouts to hide slowness"
    ),
    RULE_EXCEPT_SWALLOW: (
        "do not swallow exceptions in tests — assert the expected failure or re-raise"
    ),
    RULE_CONDITIONAL_ASSERT: (
        "avoid conditional assertions — assert unconditionally or use pytest.raises / fail()"
    ),
    RULE_SELF_MOCK: (
        "avoid mocking the module under test — patch collaborators instead of the unit under test"
    ),
    RULE_BROAD_RAISES: (
        "name the exception the code under test raises — Exception and BaseException catch everything"
    ),
    RULE_HALF_RUN: (
        "assert the case this test sets up, or split the test into one case per operand"
    ),
    RULE_EARLY_RETURN: "split the test into one test per case instead of returning early",
    RULE_UNREACHABLE: "move the assert out of the block that raises",
    RULE_UNCALLED: "call the helper, or delete it",
    RULE_EMPTY_COLLECTION: "assert first that the collection holds items",
    RULE_WEAK: "require an effective check on each tested outcome",
    RULE_COLLECTION: "materialize the collection and verify its contents",
    RULE_FAIL_ONLY: "assert the condition instead of calling pytest.fail() under it",
}


def _ast_anchor(node: ast.AST) -> str:
    """Position-independent digest of an AST subtree (fallback only)."""
    payload = ast.dump(node, annotate_fields=False)
    return hashlib.sha256(payload.encode()).hexdigest()[:12]


def _source_line_anchor(lines: list[str], line_no: int, *, prefix: str = "") -> str:
    """Anchor from the physical source line (stable across Python versions)."""
    if 0 < line_no <= len(lines):
        return f"{prefix}{lines[line_no - 1].strip()}"
    return f"{prefix}@{line_no}"


def _except_handler_anchor(handler: ast.ExceptHandler) -> str:
    if handler.type is None:
        return "bare-except"
    return ast.unparse(handler.type) if hasattr(ast, "unparse") else _ast_anchor(handler.type)


@dataclass(frozen=True)
class HonestyFinding:
    """One honesty violation."""

    path: str
    line_no: int
    rule: str
    detail: str
    anchor: str
    level: FindingLevel = "error"

    @property
    def message(self) -> str:
        """Return the user-facing message including the prescribed fix."""
        fix = _RULE_MESSAGES.get(self.rule, "fix this test-honesty violation")
        return f"{self.rule}: {self.detail}. {fix}"

    @property
    def fingerprint(self) -> str:
        """Stable key for baseline entries (path + rule + logical anchor, no line number)."""
        return f"{self.path}:{self.rule}:{self.anchor}"


@dataclass
class HonestyScanResult:
    """Aggregated findings."""

    findings: list[HonestyFinding] = field(default_factory=list)
    accepted_asserts: int = 0


def _lines(source: str) -> list[str]:
    return source.splitlines()


def _line_has_allow(lines: list[str], line_no: int) -> bool:
    """Return whether an inline honesty allow comment covers ``line_no`` (1-based)."""
    idx = line_no - 1
    for offset in (0, -1):
        pos = idx + offset
        if 0 <= pos < len(lines) and _HONESTY_ALLOW.search(lines[pos]):
            return True
    return False


def _line_has_accept(lines: list[str], line_no: int) -> bool:
    """Return whether a marker with a reason accepts the assert that starts at ``line_no``.

    The marker ends that line, or fills the comment line right above it. A marker that ends
    the statement above belongs to that statement.
    """
    if _HONESTY_ACCEPT.search(lines[line_no - 1]):
        return True
    above = lines[line_no - 2].strip() if line_no >= 2 else ""
    return above.startswith("#") and _HONESTY_ACCEPT.search(above) is not None


def _is_const_number(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, (int, float))


def _dotted_name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _dotted_name(node.value)
        if base is None:
            return None
        return f"{base}.{node.attr}"
    return None


def _sleep_callee(node: ast.Call) -> str | None:
    name = _dotted_name(node.func)
    if name in {"time.sleep", "asyncio.sleep"}:
        return name
    if isinstance(node.func, ast.Attribute) and node.func.attr == "sleep":
        base = _dotted_name(node.func.value)
        if base in {"time", "asyncio"}:
            return f"{base}.sleep"
    return None


def _module_under_test(rel_path: str) -> str | None:
    """Map ``tests/<pkg>/test_mod.py`` → ``mergecraft.<pkg>.<mod>``."""
    path = Path(rel_path)
    if path.name == "conftest.py":
        parts = path.parts
        if "tests" not in parts:
            return None
        idx = parts.index("tests")
        tail = parts[idx + 1 : -1]
        if not tail:
            return "mergecraft"
        return "mergecraft." + ".".join(tail)
    if path.suffix != ".py":
        return None
    if path.name.startswith("test_"):
        stem = path.stem.removeprefix("test_")
    elif path.name.startswith("violation_"):
        stem = path.stem.removeprefix("violation_")
    else:
        return None
    parts = path.parts
    if "tests" not in parts:
        return None
    idx = parts.index("tests")
    pkg_parts = list(parts[idx + 1 : -1])
    if pkg_parts:
        return "mergecraft." + ".".join([*pkg_parts, stem])
    return f"mergecraft.{stem}"


def _pytest_aliases(tree: ast.Module) -> tuple[set[str], set[str]]:
    """Return module aliases for pytest and callable aliases for pytest.raises."""
    modules = {"pytest"}
    raises = {"raises"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "pytest":
                    modules.add(alias.asname or "pytest")
        elif isinstance(node, ast.ImportFrom) and node.module == "pytest":
            for alias in node.names:
                if alias.name == "raises":
                    raises.add(alias.asname or "raises")
    changed = True
    while changed:
        changed = False
        for node in ast.walk(tree):
            if not isinstance(node, ast.Assign) or len(node.targets) != 1:
                continue
            target = node.targets[0]
            if not isinstance(target, ast.Name):
                continue
            dotted = _dotted_name(node.value)
            if dotted is None or not dotted.endswith(".raises"):
                continue
            if dotted.rpartition(".")[0] in modules and target.id not in raises:
                raises.add(target.id)
                changed = True
    return modules, raises


class _HonestyVisitor(ast.NodeVisitor):
    def __init__(
        self,
        *,
        rel_path: str,
        lines: list[str],
        pytest_modules: set[str] | None = None,
        raises_names: set[str] | None = None,
        filled_names: frozenset[str] = frozenset(),
    ) -> None:
        self.rel_path = rel_path
        self.lines = lines
        self.findings: list[HonestyFinding] = []
        self._under_test = _module_under_test(rel_path)
        self._current_func = "<module>"
        self._anchor_seq: dict[tuple[str, str, str], int] = {}
        self._pytest_modules = pytest_modules or {"pytest"}
        self._raises_names = raises_names or {"raises"}
        self._filled_names = filled_names
        self._flags: set[str] = set()
        self.no_raise_lines: set[int] = set()
        self.checked_helpers: set[str] = set()
        self._function_depth = 0
        self.accepted_lines: set[int] = set()

    def _scoped_anchor(self, rule: str, base: str) -> str:
        """Return ``func:base#n`` with a per-function occurrence index."""
        key = (rule, self._current_func, base)
        seq = self._anchor_seq.get(key, 0) + 1
        self._anchor_seq[key] = seq
        return f"{self._current_func}:{base}#{seq}"

    def _maybe_add(self, finding: HonestyFinding) -> None:
        if _line_has_allow(self.lines, finding.line_no):
            return
        self.findings.append(finding)

    def _add_shape(self, node: ast.stmt, *, rule: str, detail: str, code: ast.AST) -> None:
        """Record a shape finding, anchored on the source text of ``code``."""
        if rule in _ACCEPTABLE_RULES and _line_has_accept(self.lines, node.lineno):
            self.accepted_lines.add(node.lineno)
            return
        text = ast.get_source_segment("\n".join(self.lines), code) or ""
        self.findings.append(
            HonestyFinding(
                path=self.rel_path,
                line_no=node.lineno,
                rule=rule,
                detail=detail,
                anchor=self._scoped_anchor(rule, " ".join(text.split())),
            )
        )

    def visit_Assert(self, node: ast.Assert) -> None:
        known = isinstance(node.test, ast.IfExp) or _starts_with_negated_guard(node.test)
        if not known and shapes.may_skip_operand(node.test):
            self._add_shape(
                node,
                rule=RULE_HALF_RUN,
                detail="part of the assertion may never be evaluated",
                code=node.test,
            )
        elif (
            not known
            and shapes.weak_assertion(node.test)
            and not (
                isinstance(node.test, ast.BoolOp)
                and isinstance(node.test.values[0], ast.Name)
                and node.test.values[0].id in self._flags
                and not any(
                    isinstance(v, ast.Constant) and v.value is True for v in node.test.values
                )
            )
        ):
            self._add_shape(node, rule=RULE_WEAK, detail=_RULE_MESSAGES[RULE_WEAK], code=node.test)
        self.generic_visit(node)

    def _visit_test_shapes(self, node: shapes.Function) -> None:
        """Flag the ways a test function can end without having checked anything."""
        for returned in shapes.skipping_returns(node):
            self._add_shape(
                returned,
                rule=RULE_EARLY_RETURN,
                detail="return skips the assertions after it",
                code=returned,
            )
        for unreachable in shapes.unreachable_asserts(node):
            self._add_shape(
                unreachable,
                rule=RULE_UNREACHABLE,
                detail="assertion follows an unconditional raise",
                code=unreachable,
            )
        for helper in shapes.uncalled_helpers(node):
            self._add_shape(
                helper,
                rule=RULE_UNCALLED,
                detail=f"{helper.name}() holds an assertion and is never used",
                code=helper,
            )
        unproven = shapes.unproven_item_checks(node, filled=self._filled_names)
        for stmt in shapes.own_nodes(node):
            if (
                isinstance(stmt, ast.Assert)
                and stmt not in unproven
                and shapes.unchecked_collection(stmt.test)
            ):
                self._add_shape(
                    stmt,
                    rule=RULE_COLLECTION,
                    detail=_RULE_MESSAGES[RULE_COLLECTION],
                    code=stmt.test,
                )
        for stmt in shapes.ineffective_checks(node):
            self._add_shape(stmt, rule=RULE_WEAK, detail=_RULE_MESSAGES[RULE_WEAK], code=stmt)
        if not shapes.has_check(node, self.checked_helpers) and not any(
            node.lineno <= line <= (node.end_lineno or node.lineno) for line in self.no_raise_lines
        ):
            self._add_shape(node, rule=RULE_WEAK, detail="test has no check", code=node.body[0])
        for check in unproven:
            self._add_shape(
                check,
                rule=RULE_EMPTY_COLLECTION,
                detail="assertion also holds for an empty collection",
                code=check.test,
            )
        guard = shapes.guarded_fail_only(node)
        if guard is not None:
            self._add_shape(
                guard,
                rule=RULE_FAIL_ONLY,
                detail="the only check is a pytest.fail() under an if",
                code=guard.test,
            )

    def _is_pytest_raises(self, node: ast.Call) -> bool:
        name = _dotted_name(node.func)
        if name is None:
            return False
        if name in self._raises_names:
            return True
        parts = name.split(".")
        return len(parts) == 2 and parts[1] == "raises" and parts[0] in self._pytest_modules

    def visit_Call(self, node: ast.Call) -> None:
        if self._is_pytest_raises(node):
            expected = _raises_expected_exception(node)
            if expected is not None and _is_broad_exception(expected):
                expected_text = ast.unparse(expected)
                base = _source_line_anchor(self.lines, node.lineno, prefix="raises:")
                self.findings.append(
                    HonestyFinding(
                        path=self.rel_path,
                        line_no=node.lineno,
                        rule=RULE_BROAD_RAISES,
                        detail=f"pytest.raises({expected_text}) catches too much",
                        anchor=self._scoped_anchor(RULE_BROAD_RAISES, base),
                    )
                )

        sleep_name = _sleep_callee(node)
        if sleep_name and node.args and _is_const_number(node.args[0]):
            arg0 = node.args[0]
            assert isinstance(arg0, ast.Constant)
            value = arg0.value
            if isinstance(value, (int, float)) and value == 0:
                pass
            else:
                base = f"{sleep_name}({value!r})"
                self._maybe_add(
                    HonestyFinding(
                        path=self.rel_path,
                        line_no=node.lineno,
                        rule=RULE_SLEEP_CONSTANT,
                        detail=base,
                        anchor=self._scoped_anchor(RULE_SLEEP_CONSTANT, base),
                    )
                )

        suppress_name = _dotted_name(node.func)
        if suppress_name in {"contextlib.suppress", "suppress"}:
            base = _source_line_anchor(self.lines, node.lineno, prefix="suppress:")
            self._maybe_add(
                HonestyFinding(
                    path=self.rel_path,
                    line_no=node.lineno,
                    rule=RULE_EXCEPT_SWALLOW,
                    detail="contextlib.suppress swallows exceptions",
                    anchor=self._scoped_anchor(RULE_EXCEPT_SWALLOW, base),
                )
            )

        func = _dotted_name(node.func)
        is_patch = func in {"unittest.mock.patch", "mock.patch"} or (
            isinstance(node.func, ast.Name) and node.func.id == "patch"
        )
        if is_patch and node.args:
            target = node.args[0]
            if isinstance(target, ast.Constant) and isinstance(target.value, str):
                self._check_patch_target(target.value, node.lineno)
        if (
            isinstance(node.func, ast.Attribute)
            and node.func.attr == "setattr"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
        ):
            module_path = node.args[0].value
            attr = None
            if len(node.args) >= 2 and isinstance(node.args[1], ast.Constant):
                attr = node.args[1].value
            if isinstance(attr, str):
                self._check_patch_target(f"{module_path}.{attr}", node.lineno)

        self.generic_visit(node)

    def visit_Assign(self, node: ast.Assign) -> None:
        if (
            len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and node.targets[0].id == "pytest_plugins"
            and isinstance(node.value, ast.List)
        ):
            for elt in node.value.elts:
                if isinstance(elt, ast.Constant) and elt.value == "pytest_rerunfailures":
                    self._maybe_add(
                        HonestyFinding(
                            path=self.rel_path,
                            line_no=node.lineno,
                            rule=RULE_RERUN_CONFIG,
                            detail="pytest_plugins lists pytest_rerunfailures",
                            anchor="pytest_plugins:pytest_rerunfailures",
                        )
                    )
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.module == "pytest_rerunfailures":
            self._maybe_add(
                HonestyFinding(
                    path=self.rel_path,
                    line_no=node.lineno,
                    rule=RULE_RERUN_CONFIG,
                    detail="imports pytest_rerunfailures",
                    anchor="import:pytest_rerunfailures",
                )
            )
        self.generic_visit(node)

    def _visit_function(self, node: shapes.Function) -> None:
        old_flags = self._flags
        self._flags = shapes.exercised_flags(node)
        prev = self._current_func
        self._current_func = node.name
        for dec in node.decorator_list:
            self._visit_decorator(dec, context=node.name)
            self._visit_patch_decorator(dec)
        self._visit_assertions_in_body(node.body)
        if self._function_depth == 0 and node.name.startswith("test"):
            self._visit_test_shapes(node)
        self._function_depth += 1
        self.generic_visit(node)
        self._function_depth -= 1
        self._current_func = prev
        self._flags = old_flags

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._visit_function(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._visit_function(node)

    def _visit_patch_decorator(self, dec: ast.expr) -> None:
        if not isinstance(dec, ast.Call):
            return
        name = _dotted_name(dec.func)
        if (
            (
                name in {None, "patch", "mock.patch", "unittest.mock.patch"}
                or (isinstance(dec.func, ast.Name) and dec.func.id == "patch")
            )
            and dec.args
            and isinstance(dec.args[0], ast.Constant)
            and isinstance(dec.args[0].value, str)
        ):
            self._check_patch_target(dec.args[0].value, dec.lineno)

    def _visit_decorator(self, dec: ast.expr, *, context: str) -> None:
        if not isinstance(dec, ast.Call):
            if isinstance(dec, ast.Attribute) and _dotted_name(dec) == "pytest.mark.flaky":
                self._maybe_add(
                    HonestyFinding(
                        path=self.rel_path,
                        line_no=dec.lineno,
                        rule=RULE_FLAKE_MARKER,
                        detail=f"@pytest.mark.flaky on {context}",
                        anchor=f"flaky:{context}",
                    )
                )
            return
        name = _dotted_name(dec.func)
        if name == "pytest.mark.flaky" or (
            isinstance(dec.func, ast.Attribute) and dec.func.attr == "flaky"
        ):
            self._maybe_add(
                HonestyFinding(
                    path=self.rel_path,
                    line_no=dec.lineno,
                    rule=RULE_FLAKE_MARKER,
                    detail=f"flaky marker on {context}",
                    anchor=f"flaky:{context}",
                )
            )
        if name == "pytest.mark.timeout" or (
            isinstance(dec.func, ast.Attribute) and dec.func.attr == "timeout"
        ):
            seconds = _timeout_marker_seconds(dec)
            if seconds is not None and (seconds > _TIMEOUT_INFLATION_THRESHOLD or seconds <= 0):
                reason = (
                    "disables per-test timeout"
                    if seconds <= 0
                    else f"exceeds default {_DEFAULT_TIMEOUT_SECONDS}s"
                )
                anchor = f"timeout:{context}@{seconds}"
                self._maybe_add(
                    HonestyFinding(
                        path=self.rel_path,
                        line_no=dec.lineno,
                        rule=RULE_TIMEOUT_INFLATED,
                        detail=f"@pytest.mark.timeout({seconds}) on {context} ({reason})",
                        anchor=anchor,
                    )
                )
        for kw in dec.keywords:
            if kw.arg == "reruns" and _is_const_number(kw.value):
                reruns_node = kw.value
                assert isinstance(reruns_node, ast.Constant)
                reruns = reruns_node.value
                self._maybe_add(
                    HonestyFinding(
                        path=self.rel_path,
                        line_no=dec.lineno,
                        rule=RULE_RERUN_CONFIG,
                        detail=f"reruns={reruns} on {context}",
                        anchor=f"reruns:{context}@{reruns}",
                    )
                )

    def _check_patch_target(self, target: str, line_no: int) -> None:
        if not self._under_test:
            return
        if target.startswith(self._under_test):
            self._maybe_add(
                HonestyFinding(
                    path=self.rel_path,
                    line_no=line_no,
                    rule=RULE_SELF_MOCK,
                    detail=f"patch({target!r}) targets module under test {self._under_test}",
                    anchor=self._scoped_anchor(RULE_SELF_MOCK, f"patch:{target}"),
                    level="warning",
                )
            )

    def visit_Try(self, node: ast.Try) -> None:
        for handler in node.handlers:
            if _handler_swallows(handler):
                base = f"except-pass:{_except_handler_anchor(handler)}"
                self._maybe_add(
                    HonestyFinding(
                        path=self.rel_path,
                        line_no=handler.lineno,
                        rule=RULE_EXCEPT_SWALLOW,
                        detail="except block with only pass",
                        anchor=self._scoped_anchor(RULE_EXCEPT_SWALLOW, base),
                    )
                )
        self.generic_visit(node)

    def _visit_assertions_in_body(self, body: list[ast.stmt]) -> None:
        self._walk_body(body, conditional=False)

    def _walk_body(self, body: list[ast.stmt], *, conditional: bool) -> None:
        previous: ast.stmt | None = None
        for stmt in body:
            self._walk_conditional_asserts(stmt, conditional=conditional, previous=previous)
            previous = stmt

    def _walk_conditional_asserts(
        self, node: ast.stmt, *, conditional: bool, previous: ast.stmt | None = None
    ) -> None:
        if isinstance(node, ast.Assert):
            test = node.test
            guarded = _starts_with_negated_guard(test)
            if conditional or guarded or isinstance(test, ast.IfExp):
                base = _source_line_anchor(self.lines, node.lineno, prefix="assert:")
                self._maybe_add(
                    HonestyFinding(
                        path=self.rel_path,
                        line_no=node.lineno,
                        rule=RULE_CONDITIONAL_ASSERT,
                        detail="assertion depends on a conditional branch",
                        anchor=self._scoped_anchor(RULE_CONDITIONAL_ASSERT, base),
                    )
                )
            return
        if isinstance(node, ast.If):
            self._walk_body(node.body, conditional=True)
            self._walk_body(node.orelse, conditional=True)
            return
        if isinstance(node, ast.Try):
            self._walk_body(node.body, conditional=conditional)
            for handler in node.handlers:
                self._walk_body(handler.body, conditional=True)
            self._walk_body(node.orelse, conditional=conditional)
            self._walk_body(node.finalbody, conditional=conditional)
            return
        if isinstance(node, (ast.For, ast.AsyncFor, ast.While)):
            body_conditional = conditional or not _loop_body_always_runs(node, previous=previous)
            self._walk_body(node.body, conditional=body_conditional)
            self._walk_body(node.orelse, conditional=conditional)
            return
        if isinstance(node, (ast.With, ast.AsyncWith)):
            self._walk_body(node.body, conditional=conditional)
            return


def _starts_with_negated_guard(test: ast.expr) -> bool:
    """Return whether ``test`` is ``not ... or ...``."""
    return (
        isinstance(test, ast.BoolOp)
        and isinstance(test.op, ast.Or)
        and isinstance(test.values[0], ast.UnaryOp)
        and isinstance(test.values[0].op, ast.Not)
    )


def _raises_expected_exception(node: ast.Call) -> ast.expr | None:
    """Return the expected-exception argument of a ``pytest.raises`` call."""
    if node.args:
        return node.args[0]
    for kw in node.keywords:
        if kw.arg == "expected_exception":
            return kw.value
    return None


def _is_broad_exception(node: ast.expr) -> bool:
    if isinstance(node, ast.Name):
        return node.id in {"Exception", "BaseException"}
    if isinstance(node, ast.Attribute):
        return _dotted_name(node) in {"builtins.Exception", "builtins.BaseException"}
    if isinstance(node, (ast.Tuple, ast.List)):
        return any(_is_broad_exception(element) for element in node.elts)
    return False


def _nonempty_guard_before(previous: ast.stmt | None, node: ast.For) -> bool:
    """Return whether an immediately preceding guard makes a ``for`` body run once.

    ``assert name`` is taken to mean a sized container. An iterator is always true, and
    the syntax tree does not tell the two apart, so a loop over an empty one is missed.
    """
    if previous is None or not isinstance(previous, ast.Assert):
        return False
    if not isinstance(node.iter, ast.Name):
        return False
    name = node.iter.id
    test = previous.test
    if isinstance(test, ast.Name) and test.id == name:
        return True
    if isinstance(test, ast.Compare) and len(test.ops) == 1 and len(test.comparators) == 1:
        left = test.left
        op = test.ops[0]
        rhs = test.comparators[0]
        return bool(
            isinstance(left, ast.Call)
            and isinstance(left.func, ast.Name)
            and left.func.id == "len"
            and len(left.args) == 1
            and isinstance(left.args[0], ast.Name)
            and left.args[0].id == name
            and isinstance(op, (ast.Eq, ast.GtE, ast.Gt))
            and isinstance(rhs, ast.Constant)
            and isinstance(rhs.value, int)
            and not isinstance(rhs.value, bool)
            and rhs.value >= 1
        )
    return False


def _loop_body_always_runs(
    node: ast.For | ast.AsyncFor | ast.While, *, previous: ast.stmt | None = None
) -> bool:
    """Return whether every statement in the loop body is reached at least once.

    True for a ``for`` over a non-empty tuple/list/set literal, or for a ``for`` over a
    name with an immediately preceding non-empty guard (``assert name`` or
    ``assert len(name) <op> <int >= 1>``), as long as the body has no ``break`` or
    ``continue``: its asserts run exactly as if they were written out one by one.
    """
    if not isinstance(node, ast.For):
        return False
    if isinstance(node.iter, (ast.Tuple, ast.List, ast.Set)):
        if all(isinstance(element, ast.Starred) for element in node.iter.elts):
            return False
    elif not _nonempty_guard_before(previous, node):
        return False
    return not any(
        isinstance(child, (ast.Break, ast.Continue))
        for stmt in node.body
        for child in ast.walk(stmt)
    )


def _handler_swallows(handler: ast.ExceptHandler) -> bool:
    if not handler.body:
        return False
    return all(isinstance(stmt, ast.Pass) for stmt in handler.body)


def _timeout_marker_seconds(dec: ast.Call) -> int | float | None:
    if dec.args and _is_const_number(dec.args[0]):
        val = dec.args[0].value
        return val if isinstance(val, (int, float)) else None
    for kw in dec.keywords:
        if kw.arg in {"timeout", "seconds", None} and _is_const_number(kw.value):
            val = kw.value.value
            return val if isinstance(val, (int, float)) else None
    return None


HONESTY_RUFF_EXCLUDE = "tests/scripts/fixtures/test_honesty"


def scan_file(path: Path, *, repo: Path) -> HonestyScanResult:
    """Scan one Python file under ``tests/``."""
    rel = path.relative_to(repo).as_posix()
    try:
        source = path.read_text(encoding="utf-8")
    except OSError:
        return HonestyScanResult()
    lines = _lines(source)
    try:
        tree = ast.parse(source, filename=rel)
    except SyntaxError:
        return HonestyScanResult()
    pytest_modules, raises_names = _pytest_aliases(tree)
    visitor = _HonestyVisitor(
        rel_path=rel,
        lines=lines,
        pytest_modules=pytest_modules,
        raises_names=raises_names,
        filled_names=shapes.filled_module_names(tree),
    )
    if "# honesty: no-raise" in source:
        visitor.no_raise_lines = {
            token.start[0]
            for token in tokenize.generate_tokens(io.StringIO(source).readline)
            if token.type == tokenize.COMMENT and token.string.strip() == "# honesty: no-raise"
        }
    visitor.checked_helpers = {
        n.name
        for n in tree.body
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
        and not n.name.startswith("test")
        and shapes.has_check(n, set())
    }
    visitor.visit(tree)
    return HonestyScanResult(
        findings=visitor.findings, accepted_asserts=len(visitor.accepted_lines)
    )


def _is_honesty_scannable(rel: Path) -> bool:
    posix = rel.as_posix()
    if not posix.startswith("tests/"):
        return False
    if rel.parts[:2] == ("tests", "analyzers") and "fixtures" in rel.parts:
        return False
    return rel.parts[:4] != ("tests", "scripts", "fixtures", "test_honesty")


def iter_test_files(targets: list[Path], *, repo: Path) -> list[Path]:
    """Expand paths to concrete test-tree Python files."""
    files: list[Path] = []
    for target in targets:
        if target.is_file():
            if target.suffix == ".py":
                files.append(target)
            continue
        if not target.is_dir():
            continue
        for path in sorted(target.rglob("*.py")):
            rel = path.relative_to(repo)
            if _is_honesty_scannable(rel):
                files.append(path)
    return files


def _resolve_targets(targets: list[Path], *, repo: Path) -> list[Path]:
    resolved: list[Path] = []
    for target in targets:
        path = Path(target)
        path = (repo / path).resolve() if not path.is_absolute() else path.resolve()
        resolved.append(path)
    return resolved


def scan_paths(targets: list[Path], *, repo: Path) -> HonestyScanResult:
    """Scan many paths and merge findings."""
    merged = HonestyScanResult()
    for path in iter_test_files(_resolve_targets(targets, repo=repo), repo=repo):
        scanned = scan_file(path, repo=repo)
        merged.findings.extend(scanned.findings)
        merged.accepted_asserts += scanned.accepted_asserts
    return merged
