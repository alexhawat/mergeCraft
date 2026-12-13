"""A short temporary directory, so a Unix socket path fits the platform's limit."""

from __future__ import annotations

import shutil
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

__all__ = ["socket_dir"]


@pytest.fixture
def socket_dir() -> Iterator[Path]:
    """Yield an empty short directory and remove it afterwards."""
    base = "/tmp" if Path("/tmp").is_dir() else None
    directory = Path(tempfile.mkdtemp(prefix="mc-sock-", dir=base))
    try:
        yield directory
    finally:
        shutil.rmtree(directory, ignore_errors=True)
