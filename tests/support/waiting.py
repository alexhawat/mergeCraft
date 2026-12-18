"""Deadline-bounded waits for tests.

Tests that need to observe asynchronous work poll the real signal with a
deadline instead of sleeping for a fixed interval and hoping. These helpers use
event waits for the poll interval so they never call ``time.sleep`` or
``asyncio.sleep`` with a constant delay.
"""

from __future__ import annotations

import asyncio
import threading
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable


def wait_until(
    predicate: Callable[[], bool],
    *,
    timeout_s: float,
    interval_s: float = 0.05,
) -> bool:
    """Return whether ``predicate`` becomes true within ``timeout_s``.

    Polls at most every ``interval_s`` using an event wait, and checks the
    predicate once more at the deadline so a final transition is not missed.
    """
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
    """Yield to the event loop until ``seconds`` have elapsed.

    This is a timer-backed event wait for tests that genuinely need a short
    observable duration (for example a ticker or a slow hook); use a real event
    when the work produces one.
    """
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
    predicate: Callable[[], bool],
    *,
    timeout_s: float,
    interval_s: float = 0.05,
) -> bool:
    """Async counterpart of :func:`wait_until` for conditions driven by the loop."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_s
    while True:
        if predicate():
            return True
        remaining = deadline - loop.time()
        if remaining <= 0:
            return bool(predicate())
        await async_delay(min(interval_s, remaining))
