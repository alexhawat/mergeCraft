"""Positive fixture: narrow ``pytest.raises`` spellings stay allowed."""

from __future__ import annotations

import pytest


def test_raises_specific_exception() -> None:
    with pytest.raises(ValueError, match="boom"):
        raise ValueError("boom")


def test_raises_tuple_of_specific_exceptions() -> None:
    with pytest.raises((ValueError, TypeError)):
        raise TypeError("boom")
