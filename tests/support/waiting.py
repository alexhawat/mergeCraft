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


async def async_delay(seconds: float) -> None:
    """Wait ``seconds`` on a timer-backed event so the event loop stays free."""
    if seconds <= 0:
        await asyncio.sleep(0)
        return
    tick = asyncio.Event()
    handle = asyncio.get_running_loop().call_later(seconds, tick.set)
    try:
        await tick.wait()
    finally:
        handle.cancel()


async def await_until(
    predicate: Callable[[], bool], *, timeout_s: float, interval_s: float = 0.05
) -> bool:
    """Async counterpart of :func:`wait_until` for loop-driven conditions."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_s
    while True:
        if predicate():
            return True
        remaining = deadline - loop.time()
        if remaining <= 0:
            return bool(predicate())
        await async_delay(min(interval_s, remaining))
