"""Negative fixtures: shapes that must stay conditional even around a guard."""

from __future__ import annotations


def test_guard_on_another_name(items: list[int], other: list[int]) -> None:
    assert other
    for item in items:
        assert item


def test_guard_after_the_loop(items: list[int]) -> None:
    for item in items:
        assert item
    assert items


def test_guard_with_or(items: list[int], flag: bool) -> None:
    assert items or flag
    for item in items:
        assert item


def test_while_loop(flag: bool) -> None:
    assert flag
    while flag:
        assert flag


def test_guard_before_if_branch(items: list[int], flag: bool) -> None:
    assert items
    if flag:
        for item in items:
            assert item
