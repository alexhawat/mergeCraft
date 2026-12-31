"""Fixtures shared by the review-history tests."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.history.support import FakeHistoryScm, demo_repository

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture(autouse=True)
def _hermetic_publisher(monkeypatch: pytest.MonkeyPatch) -> None:
    """Resolve the publisher from the fake's approval check, never from this checkout."""
    monkeypatch.delenv("MERGECRAFT_REVIEWER_BOT_LOGIN", raising=False)
    monkeypatch.delenv("MERGECRAFT_HISTORY_DIR", raising=False)
    monkeypatch.setattr("mergecraft.findings.ledger_io._publisher_login_from_config", "")


@pytest.fixture
def scm() -> FakeHistoryScm:
    """Return a read-only fake serving the demo repository."""
    return demo_repository()


@pytest.fixture
def index_path(tmp_path: Path) -> Path:
    """Return where a test keeps its index."""
    return tmp_path / "history" / "index.sqlite3"
