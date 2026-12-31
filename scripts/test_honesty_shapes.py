"""Shapes of tests that can pass without checking anything.

``test_honesty_visitors`` turns each hit into a finding. The functions here only read
the syntax tree: they know nothing about baselines, markers or paths.

Module: scripts.test_honesty_shapes
Depends: ast, collections.abc

Exports:
    may_skip_operand — whether an assert can pass with part of it never evaluated.
    skipping_returns — ``return`` statements that can skip a later assert.
    unreachable_asserts — asserts after an unconditional ``raise``.
    uncalled_helpers — nested functions holding an assert that the test never uses.
    filled_module_names — module-level names bound to a non-empty collection.
    unproven_item_checks — checks of every item of a name not shown to hold any.
    guarded_fail_only — the ``if`` around ``pytest.fail()`` when a test checks nothing else.
"""

from __future__ import annotations

import ast
import operator
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

Function = ast.FunctionDef | ast.AsyncFunctionDef
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)
_LOOPS = (ast.For, ast.AsyncFor, ast.While)
_BRANCHES = (ast.If, ast.ExceptHandler, ast.Match, *_LOOPS)
_COMPREHENSIONS = (ast.GeneratorExp, ast.ListComp, ast.SetComp, ast.DictComp)
_COPIES = frozenset({"dict", "frozenset", "list", "set", "sorted", "tuple"})


def own_nodes(function: Function) -> Iterator[ast.AST]:
    """Yield the nodes of ``function`` in source order, without nested scopes' bodies."""
    pending: list[ast.AST] = list(function.body)
    while pending:
        node = pending.pop(0)
        yield node
        if not isinstance(node, _SCOPES):
            pending[:0] = ast.iter_child_nodes(node)


def _holds_assert(nodes: Sequence[ast.AST]) -> bool:
    """Return whether one of ``nodes`` runs an assert, nested scopes left out."""
    pending = list(nodes)
    while pending:
        node = pending.pop()
        if isinstance(node, ast.Assert):
            return True
        if not isinstance(node, _SCOPES):
            pending.extend(ast.iter_child_nodes(node))
    return False


def _called_name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        return node.func.id
    return None


def _strip_negation(node: ast.expr, negated: bool = False) -> tuple[ast.expr, bool]:
    """Drop ``not``, ``bool(...)`` and ``is True`` around ``node``; return its polarity."""
    while True:
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            node, negated = node.operand, not negated
        elif isinstance(node, ast.Call) and _called_name(node) == "bool" and len(node.args) == 1:
            node = node.args[0]
        elif (
            isinstance(node, ast.Compare)
            and len(node.ops) == 1
            and isinstance(node.ops[0], (ast.Is, ast.Eq))
            and isinstance(node.comparators[0], ast.Constant)
            and node.comparators[0].value is True
        ):
            node = node.left
        else:
            return node, negated


def _is_guard(node: ast.expr, negated: bool) -> bool:
    """Return whether an ``or`` operand states what is absent instead of what is right."""
    node, negated = _strip_negation(node, negated)
    if isinstance(node, ast.BoolOp):
        # Only an operand that needs all its parts (``a and not b``) hides a guard here;
        # ``may_skip_operand`` visits a nested ``or`` by itself.
        needs_all = isinstance(node.op, ast.Or) if negated else isinstance(node.op, ast.And)
        return needs_all and any(_is_guard(value, negated) for value in node.values)
    if negated:
        return True
    if not isinstance(node, ast.Compare):
        return False
    return any(
        isinstance(op, (ast.NotEq, ast.NotIn, ast.IsNot))
        or (isinstance(op, ast.Is) and isinstance(right, ast.Constant) and right.value is None)
        for op, right in zip(node.ops, node.comparators, strict=True)
    )


def may_skip_operand(test: ast.expr, *, negated: bool = False) -> bool:
    """Return whether ``test`` can hold while the operand that checks the result never runs.

    True for an ``or`` with an operand that is negated or tests for absence, in either
    order, and for a conditional expression, wherever they decide the truth of the assert
    (inside ``and``, ``or``, ``not``, ``bool()`` or ``is True``). ``not (a and b)`` is an
    ``or`` of two negations. A conditional expression that only picks a compared value
    (``x == (1 if flag else 2)``) compares in every case and is not reported.
    """
    node, negated = _strip_negation(test, negated)
    if isinstance(node, ast.IfExp):
        return True
    if not isinstance(node, ast.BoolOp):
        return False
    needs_one = isinstance(node.op, ast.And) if negated else isinstance(node.op, ast.Or)
    if needs_one and any(_is_guard(value, negated) for value in node.values):
        return True
    return any(may_skip_operand(value, negated=negated) for value in node.values)


def _blocks(node: ast.AST) -> Iterator[list[ast.stmt]]:
    """Yield the statement blocks directly under ``node``."""
    for name in ("body", "orelse", "finalbody"):
        block = getattr(node, name, None)
        if isinstance(block, list):
            yield block
    for name in ("handlers", "cases"):
        for child in getattr(node, name, []):
            yield child.body


def skipping_returns(function: Function) -> list[ast.Return]:
    """Return the ``return`` statements that can end ``function`` before a later assert."""
    found: list[ast.Return] = []

    def walk(block: list[ast.stmt], *, assert_follows: bool) -> None:
        for index, stmt in enumerate(block):
            follows = assert_follows or _holds_assert(block[index + 1 :])
            if isinstance(stmt, ast.Return) and follows:
                found.append(stmt)
            elif not isinstance(stmt, _SCOPES):
                for inner in _blocks(stmt):
                    walk(inner, assert_follows=follows)

    walk(function.body, assert_follows=False)
    return found


def unreachable_asserts(function: Function) -> list[ast.stmt]:
    """Return each statement holding an assert that follows a ``raise`` in its own block."""
    found: list[ast.stmt] = []
    for node in (function, *own_nodes(function)):
        if isinstance(node, _SCOPES) and node is not function:
            continue
        for block in _blocks(node):
            raised = False
            for stmt in block:
                if raised and _holds_assert([stmt]):
                    found.append(stmt)
                raised = raised or isinstance(stmt, ast.Raise)
    return found


def uncalled_helpers(function: Function) -> list[Function]:
    """Return nested functions that hold an assert and that ``function`` never names."""
    found: list[Function] = []
    for helper in own_nodes(function):
        if not isinstance(helper, _FUNCTIONS) or helper.decorator_list:
            continue
        inside = {id(node) for node in ast.walk(helper)}
        named = any(
            isinstance(node, ast.Name) and node.id == helper.name and id(node) not in inside
            for node in ast.walk(function)
        )
        if not named and _holds_assert(helper.body):
            found.append(helper)
    return found


def _is_filled(node: ast.expr) -> bool:
    """Return whether ``node`` is written out with at least one item."""
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return any(not isinstance(element, ast.Starred) for element in node.elts)
    if isinstance(node, ast.Dict):
        return any(key is not None for key in node.keys)
    if isinstance(node, ast.Constant):
        return isinstance(node.value, (str, bytes)) and bool(node.value)
    if isinstance(node, _COMPREHENSIONS):
        return all(_is_filled(loop.iter) and not loop.ifs for loop in node.generators)
    if isinstance(node, ast.Call) and _called_name(node) in _COPIES and len(node.args) == 1:
        return _is_filled(node.args[0])
    return False


def _source_name(node: ast.expr) -> str | None:
    """Return the name whose items ``node`` is made of, through copies and comprehensions."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Call) and _called_name(node) in _COPIES and len(node.args) == 1:
        return _source_name(node.args[0])
    if isinstance(node, _COMPREHENSIONS):
        return _source_name(node.generators[0].iter)
    return None


def _names_shown_by_compare(left: ast.expr, op: ast.cmpop, right: ast.expr) -> Iterator[str | None]:
    if isinstance(op, ast.In):
        yield _source_name(right)
    if isinstance(op, (ast.Eq, ast.GtE)) and _is_filled(right):
        yield _source_name(left)
    if isinstance(op, ast.Eq) and _is_filled(left):
        yield _source_name(right)
    if (
        isinstance(op, ast.NotEq)
        and isinstance(right, (ast.List, ast.Dict))
        and not _is_filled(right)
    ):
        yield _source_name(left)
    if (
        isinstance(left, ast.Call)
        and _called_name(left) == "len"
        and len(left.args) == 1
        and isinstance(right, ast.Constant)
        and isinstance(right.value, int)
    ):
        least = 0 if isinstance(op, ast.Gt) else 1
        if isinstance(op, (ast.Eq, ast.GtE, ast.Gt)) and right.value >= least:
            yield _source_name(left.args[0])


def _names_shown_filled(test: ast.expr) -> set[str]:
    """Return the names that hold at least one item whenever ``test`` is true."""
    if isinstance(test, ast.BoolOp):
        if isinstance(test.op, ast.Or):
            return set()
        return set().union(*(_names_shown_filled(value) for value in test.values))
    names: set[str | None] = set()
    if isinstance(test, ast.Name):
        names.add(test.id)
    elif isinstance(test, ast.Call) and _called_name(test) == "any" and test.args:
        names.add(_source_name(test.args[0]))
    elif isinstance(test, ast.Compare) and len(test.ops) == 1:
        names.update(_names_shown_by_compare(test.left, test.ops[0], test.comparators[0]))
        # ``name[0]`` raises on an empty sequence, so the compare cannot pass on one.
        names.update(
            side.value.id
            for side in (test.left, test.comparators[0])
            if isinstance(side, ast.Subscript)
            and isinstance(side.value, ast.Name)
            and not isinstance(side.slice, ast.Slice)
        )
    return {name for name in names if name is not None}


def _checked_name(test: ast.expr) -> str | None:
    """Return the name that ``all(...)`` or ``not any(...)`` runs over, if ``test`` is one."""
    node, negated = _strip_negation(test)
    if _called_name(node) != ("any" if negated else "all"):
        return None
    assert isinstance(node, ast.Call)
    if len(node.args) != 1:
        return None
    items = node.args[0]
    if isinstance(items, _COMPREHENSIONS):
        items = items.generators[0].iter
    return items.id if isinstance(items, ast.Name) else None


def _bound_names(stmt: ast.AST) -> Iterator[tuple[str, bool]]:
    """Yield each name ``stmt`` binds and whether it is bound to written-out items."""
    if isinstance(stmt, (ast.Assign, ast.AnnAssign)) and stmt.value is not None:
        targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
        for target in targets:
            if isinstance(target, ast.Name):
                yield target.id, _is_filled(stmt.value)
            else:
                yield from ((name, False) for name in _stored_names(target))
    else:
        # Blocks included: a name rebound in one of them is no longer proven after it.
        for name in _stored_names(stmt):
            yield name, False


def _stored_names(node: ast.AST) -> Iterator[str]:
    for child in ast.walk(node):
        if isinstance(child, ast.Name) and isinstance(child.ctx, ast.Store):
            yield child.id


def filled_module_names(tree: ast.Module) -> frozenset[str]:
    """Return module-level names bound to written-out, non-empty collections."""
    return frozenset(name for stmt in tree.body for name, filled in _bound_names(stmt) if filled)


def unproven_item_checks(function: Function, *, filled: frozenset[str]) -> list[ast.Assert]:
    """Return asserts over every item of a name that no earlier assert showed non-empty.

    ``all(...)`` and ``not any(...)`` hold for an empty collection; ``any(...)`` fails for
    one, so it is no finding and even proves that the name holds an item. ``filled`` names
    the module's own non-empty collections. An assert in a branch or a loop proves nothing
    for the statements after it.
    """
    found: list[ast.Assert] = []

    def walk(block: list[ast.stmt], shown: set[str]) -> None:
        for stmt in block:
            if isinstance(stmt, ast.Assert):
                test = stmt.test
                conjunction = isinstance(test, ast.BoolOp) and isinstance(test.op, ast.And)
                parts = test.values if isinstance(test, ast.BoolOp) and conjunction else [test]
                unproven = False
                for part in parts:
                    name = _checked_name(part)
                    unproven = unproven or (name is not None and name not in shown)
                    shown |= _names_shown_filled(part)
                if unproven:
                    found.append(stmt)
                continue
            if isinstance(stmt, _SCOPES):
                continue
            for name, is_filled in _bound_names(stmt):
                (shown.add if is_filled else shown.discard)(name)
            branches = isinstance(stmt, (*_BRANCHES, ast.Try, ast.TryStar))
            for inner in _blocks(stmt):
                walk(inner, set(shown) if branches else shown)

    walk(function.body, set(filled))
    return found


def _is_pytest_call(node: ast.AST, names: frozenset[str]) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in names
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "pytest"
    )


def _is_check(node: ast.AST) -> bool:
    if isinstance(node, ast.Assert) or _is_pytest_call(node, frozenset({"raises", "warns"})):
        return True
    if not isinstance(node, ast.Call):
        return False
    name = node.func.attr if isinstance(node.func, ast.Attribute) else _called_name(node)
    return name is not None and name.lstrip("_").startswith(("assert", "check", "expect"))


def guarded_fail_only(function: Function) -> ast.If | None:
    """Return the first ``if`` around ``pytest.fail()`` when ``function`` checks nothing else."""
    if any(_is_check(node) for node in ast.walk(function)):
        return None
    for node in own_nodes(function):
        if isinstance(node, ast.If) and any(
            _is_pytest_call(child, frozenset({"fail"})) for child in ast.walk(node)
        ):
            return node
    return None


_COMPARISONS = {
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
}


def _literal_success(node: ast.Compare) -> bool:
    """Check a single value comparison only when both sides are literal data."""
    compare = _COMPARISONS.get(type(node.ops[0]))
    # literal_eval accepts set(), but the test may have rebound that name.
    if compare is None or any(isinstance(n, ast.Call) for n in ast.walk(node)):
        return False
    try:
        return compare(ast.literal_eval(node.left), ast.literal_eval(node.comparators[0]))
    except (TypeError, ValueError):
        # Dynamic operands, unhashable keys and incompatible ordering prove nothing.
        return False


def _trivial(node: ast.expr) -> bool:
    if isinstance(node, (ast.List, ast.Tuple, ast.Set, ast.Dict)):
        return _is_filled(node)
    if isinstance(node, ast.Constant):
        return bool(node.value)
    if not isinstance(node, ast.Compare) or len(node.ops) != 1:
        return False
    left, right, op = node.left, node.comparators[0], node.ops[0]
    if isinstance(op, ast.Eq) and isinstance(left, ast.Name):
        return isinstance(right, ast.Name) and left.id == right.id
    return _literal_success(node) or (
        _called_name(left) == "len"
        and isinstance(op, ast.GtE)
        and isinstance(right, ast.Constant)
        and right.value == 0
    )


def _absence_operand(node: ast.expr) -> bool:
    if isinstance(node, (ast.Name, ast.NamedExpr)) or _called_name(node) == "isinstance":
        return True
    if not isinstance(node, ast.Compare) or len(node.ops) != 1:
        return False
    right, op = node.comparators[0], node.ops[0]
    if isinstance(right, (ast.List, ast.Tuple)) and not right.elts:
        return isinstance(op, ast.Eq)
    if not isinstance(right, ast.Constant):
        return False
    if right.value is False and isinstance(op, (ast.Is, ast.Eq)):
        return True
    return _called_name(node.left) == "len" and (
        (right.value == 0 and isinstance(op, (ast.Eq, ast.LtE)))
        or (right.value == 1 and isinstance(op, ast.Lt))
    )


def weak_assertion(test: ast.expr) -> bool:
    """Catch vacuous successes without interpreting calls or evaluating source."""
    if isinstance(test, ast.BoolOp) and isinstance(test.op, ast.Or):
        return _absence_operand(test.values[0]) or any(_trivial(v) for v in test.values)
    return _trivial(test)


def unchecked_collection(test: ast.expr) -> bool:
    """Calls, filters and attributes need their own evidence of non-emptiness."""
    node, negated = _strip_negation(test)
    if not isinstance(node, ast.Call) or len(node.args) != 1:
        return False
    if _called_name(node) != ("any" if negated else "all"):
        return False
    items = node.args[0]
    if isinstance(items, _COMPREHENSIONS):
        if len(items.generators) > 1 or items.generators[0].ifs:
            return True
        items = items.generators[0].iter
    return not isinstance(items, ast.Name) and not _is_filled(items)


def ineffective_checks(function: Function) -> Iterator[ast.stmt]:
    """Report controls that can discard the only test result."""
    nodes = list(own_nodes(function))
    first = min(
        ((n.lineno, n.col_offset) for n in nodes if isinstance(n, ast.Assert)), default=None
    )
    for node in nodes:
        if (
            isinstance(node, ast.ExceptHandler)
            and isinstance(node.type, ast.Name)
            and node.type.id == "AssertionError"
        ) and not any(
            isinstance(n, ast.Raise) or _is_pytest_call(n, frozenset({"fail"}))
            for n in ast.walk(node)
        ):
            yield node.body[0]
        if isinstance(node, ast.With) and any(
            _is_pytest_call(i.context_expr, frozenset({"raises"})) for i in node.items
        ):
            for pos, stmt in enumerate(node.body):
                if isinstance(stmt, ast.Assert) and any(
                    isinstance(s, ast.Expr) and isinstance(s.value, ast.Call)
                    for s in node.body[:pos]
                ):
                    yield stmt
        if (
            isinstance(node, ast.Expr)
            and _is_pytest_call(node.value, frozenset({"skip"}))
            and first is not None
            and (node.lineno, node.col_offset) < first
        ):
            # Capability checks on the host are independent of the value under test.
            assigned = {
                name
                for n in nodes
                if isinstance(n, ast.Assign) and n.lineno < node.lineno
                for name in _stored_names(n)
            }
            if node in function.body or any(
                isinstance(n, ast.If)
                and node in ast.walk(n)
                and any(
                    isinstance(ref, ast.Name) and ref.id in assigned for ref in ast.walk(n.test)
                )
                for n in nodes
            ):
                yield node
        if (
            isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Name)
            and any(
                isinstance(n, _FUNCTIONS) and n.name == node.value.id and _holds_assert(n.body)
                for n in nodes
            )
        ):
            yield node


def has_check(function: Function, helpers: set[str]) -> bool:
    """Recognise helper calls as well as native pytest checks."""
    for node in own_nodes(function):
        if _is_check(node) or _is_pytest_call(node, frozenset({"fail", "skip", "xfail"})):
            return True
        if isinstance(node, ast.Call) and _called_name(node) in helpers:
            return True
        if isinstance(node, _FUNCTIONS) and _holds_assert(node.body):
            return True  # checked separately by uncalled_helpers
    return False


def exercised_flags(function: Function) -> set[str]:
    """Only exempt a direct boolean parameter demonstrably run both ways."""
    flags: set[str] = set()
    for decorator in function.decorator_list:
        if not isinstance(decorator, ast.Call) or len(decorator.args) < 2:
            continue
        if not isinstance(decorator.func, ast.Attribute) or decorator.func.attr != "parametrize":
            continue
        key, values = decorator.args[:2]
        if not isinstance(key, ast.Constant) or not isinstance(key.value, str):
            continue
        if isinstance(values, (ast.List, ast.Tuple)) and {
            v.value
            for v in values.elts
            if isinstance(v, ast.Constant) and isinstance(v.value, bool)
        } == {True, False}:
            flags.add(key.value)
    return flags
