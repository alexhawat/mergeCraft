"""Negative fixtures: broad ``pytest.raises`` spellings (``broad_raises`` rule)."""

from __future__ import annotations

import pytest

raises = pytest.raises


def test_raises_exception_alone() -> None:
    with raises(Exception):
        raise RuntimeError("boom")


def test_raises_base_exception_alone() -> None:
    with raises(BaseException):
        raise RuntimeError("boom")


def test_raises_exception_in_tuple() -> None:
    with raises((ValueError, Exception)):
        raise ValueError("boom")


def test_raises_base_exception_in_tuple() -> None:
    with raises((BaseException, ValueError)):
        raise ValueError("boom")


def test_raises_exception_with_match() -> None:
    with raises(Exception, match="boom"):
        raise RuntimeError("boom")


def test_raises_base_exception_with_match() -> None:
    with raises(BaseException, match="boom"):
        raise RuntimeError("boom")


def test_raises_tuple_with_match() -> None:
    with raises((Exception, ValueError), match="boom"):
        raise ValueError("boom")
