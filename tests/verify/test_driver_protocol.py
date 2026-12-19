"""Driver protocol methods are exercised against the in-process fake — no browser."""

from __future__ import annotations

import inspect
import subprocess
import sys
from pathlib import Path
from typing import get_type_hints

import pytest

from tests.verify.fake_driver import FakeBrowserDriver, FakeUnreachableError
from tests.verify.support import (
    CANARY_TOKEN,
    SECRET_ENV_NAME,
    import_verify,
    require_symbol,
)

PROTOCOL_METHODS: tuple[str, ...] = (
    "navigate",
    "extract_text",
    "click",
    "fill",
    "type_text",
    "press_key",
    "scroll",
    "screenshot",
    "get_cookies",
    "set_cookies",
    "console_messages",
)

_VERIFY_SEAM_MODULES: tuple[str, ...] = (
    "mergecraft.verify.artifacts",
    "mergecraft.verify.driver",
    "mergecraft.verify.extra",
    "mergecraft.verify.jev_seam",
    "mergecraft.verify.models",
    "mergecraft.verify.review",
    "mergecraft.verify.runner",
)

# Runs in a fresh interpreter: records every Playwright lookup while the seam
# modules named in argv are imported, then prints them comma-separated.
_PLAYWRIGHT_IMPORT_PROBE = """
import importlib
import sys


class _RecordPlaywright:
    def __init__(self):
        self.attempts = []

    def find_spec(self, fullname, path=None, target=None):
        if fullname.split(".", 1)[0] == "playwright":
            self.attempts.append(fullname)
        return None


probe = _RecordPlaywright()
sys.meta_path.insert(0, probe)
for name in sys.argv[1:]:
    importlib.import_module(name)
print(",".join(probe.attempts))
"""


def test_protocol_declares_every_driver_method() -> None:
    driver_mod = import_verify("driver")
    protocol = require_symbol(driver_mod, "BrowserDriver")
    hints = get_type_hints(protocol)
    assert PROTOCOL_METHODS
    for name in PROTOCOL_METHODS:
        assert hasattr(protocol, name), name
        assert name in hints or callable(getattr(protocol, name, None))


def test_fake_satisfies_protocol() -> None:
    driver_mod = import_verify("driver")
    protocol = require_symbol(driver_mod, "BrowserDriver")
    fake = FakeBrowserDriver()
    assert isinstance(fake, protocol)


@pytest.mark.parametrize("method_name", PROTOCOL_METHODS)
def test_fake_exposes_each_protocol_method_as_async(method_name: str) -> None:
    method = getattr(FakeBrowserDriver(), method_name, None)
    assert callable(method), method_name
    assert inspect.iscoroutinefunction(method), method_name


def test_protocol_method_set_matches_the_fake() -> None:
    """The protocol and the shared fake declare exactly the same surface."""
    driver_mod = import_verify("driver")
    protocol = require_symbol(driver_mod, "BrowserDriver")
    declared = {
        name
        for name in dir(protocol)
        if not name.startswith("_") and callable(getattr(protocol, name, None))
    }
    assert declared == set(PROTOCOL_METHODS)
    assert PROTOCOL_METHODS
    for name in PROTOCOL_METHODS:
        assert callable(getattr(FakeBrowserDriver, name, None)), name


async def test_scroll_defaults_to_no_movement() -> None:
    fake = FakeBrowserDriver()
    await fake.scroll()
    assert ("scroll", (0, 0)) in fake.calls


async def test_fake_navigate_click_fill_type_press_scroll(tmp_path: Path) -> None:
    driver_mod = import_verify("driver")
    protocol = require_symbol(driver_mod, "BrowserDriver")
    fake: FakeBrowserDriver = FakeBrowserDriver(page_text="hello")
    assert isinstance(fake, protocol)
    await fake.navigate("http://127.0.0.1:8765/")
    assert fake.current_url == "http://127.0.0.1:8765/"
    assert await fake.extract_text() == "hello"
    await fake.click("#clear")
    await fake.fill("#password", "typed-in-driver-only")
    await fake.type_text("more")
    await fake.press_key("Enter")
    await fake.scroll(x=0, y=100)
    shot = await fake.screenshot(tmp_path / "page.png")
    assert shot.is_file()
    names = [call[0] for call in fake.calls]
    for method in (
        "navigate",
        "extract_text",
        "click",
        "fill",
        "type_text",
        "press_key",
        "scroll",
        "screenshot",
    ):
        assert method in names


async def test_cookies_are_set_and_read_by_name() -> None:
    """Cookie handling records names; tests never assert a credential value is correct."""
    driver_mod = import_verify("driver")
    protocol = require_symbol(driver_mod, "BrowserDriver")
    fake = FakeBrowserDriver()
    assert isinstance(fake, protocol)
    await fake.set_cookies([{"name": SECRET_ENV_NAME, "value": "must-not-be-required-by-tests"}])
    cookies = await fake.get_cookies()
    assert [item["name"] for item in cookies] == [SECRET_ENV_NAME]


async def test_console_messages_are_readable() -> None:
    driver_mod = import_verify("driver")
    protocol = require_symbol(driver_mod, "BrowserDriver")
    fake = FakeBrowserDriver(
        console=[{"level": "error", "text": f"token={CANARY_TOKEN}"}],
    )
    assert isinstance(fake, protocol)
    messages = await fake.console_messages()
    assert messages[0]["level"] == "error"
    assert CANARY_TOKEN in messages[0]["text"]


async def test_screenshot_writes_a_file(tmp_path: Path) -> None:
    driver_mod = import_verify("driver")
    protocol = require_symbol(driver_mod, "BrowserDriver")
    fake = FakeBrowserDriver()
    assert isinstance(fake, protocol)
    path = await fake.screenshot(tmp_path / "after-auth.png")
    assert path.exists()
    assert path.read_bytes().startswith(b"\x89PNG")


async def test_unreachable_url_raises_on_protocol_navigate() -> None:
    driver_mod = import_verify("driver")
    protocol = require_symbol(driver_mod, "BrowserDriver")
    fake = FakeBrowserDriver(unreachable_urls={"http://127.0.0.1:1/gone"})
    assert isinstance(fake, protocol)
    with pytest.raises(FakeUnreachableError) as exc_info:
        await fake.navigate("http://127.0.0.1:1/gone")
    assert exc_info.value.url == "http://127.0.0.1:1/gone"


def test_protocol_module_does_not_import_playwright() -> None:
    """Nothing in the verify seam may import Playwright, even behind ``try``/``except``.

    The package ``__init__`` re-exports nothing, so importing one submodule no
    longer loads the rest; every seam module is named explicitly. A fresh
    interpreter keeps earlier tests from having preloaded them, and the probe
    records lookups so the check holds whether or not Playwright is installed.
    """
    result = subprocess.run(
        [sys.executable, "-c", _PLAYWRIGHT_IMPORT_PROBE, *_VERIFY_SEAM_MODULES],
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "", f"Playwright lookups: {result.stdout.strip()}"
