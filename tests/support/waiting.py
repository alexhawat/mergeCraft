"""Deadline-bounded polling helpers for tests (no constant sleeps)."""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Callable


def wait_until(
    predicate: Callable[[], bool], *, timeout_s: float, interval_s: float = 0.05
) -> bool:
    """Poll ``predicate`` with event waits until it is true or ``timeout_s`` expires."""
    deadline = time.monotonic() + timeout_s
    gate = threading.Event()
    while True:
        if predicate():
            return True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return bool(predicate())
        gate.wait(min(interval_s, remaining))


async def await_until(predicate: Callable[[], bool], *, timeout_s: float) -> bool:
    """Async counterpart of :func:`wait_until` for loop-driven conditions."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_s
    while True:
        if predicate():
            return True
        if loop.time() >= deadline:
            return bool(predicate())
        await asyncio.sleep(0)
