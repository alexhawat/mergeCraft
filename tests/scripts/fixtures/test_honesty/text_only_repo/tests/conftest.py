"""Fixtures defined outside the test module for the text-only counter fixtures."""

from __future__ import annotations

import pytest


@pytest.fixture
def outside_fixture() -> int:
    return 7
