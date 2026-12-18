"""Positive fixtures: non-empty guards before a ``for`` loop make its asserts run."""

from __future__ import annotations


def test_guarded_for_with_name_assert(items: list[int]) -> None:
    assert items
    for item in items:
        assert item


def test_guarded_for_with_len_equal_one(items: list[int]) -> None:
    assert len(items) == 1
    for item in items:
        assert item


def test_guarded_for_with_len_at_least_one(items: list[int]) -> None:
    assert len(items) >= 1
    for item in items:
        assert item


def test_guarded_for_with_len_greater_than_one(items: list[int]) -> None:
    assert len(items) > 1
    for item in items:
        assert item
