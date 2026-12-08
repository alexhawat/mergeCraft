"""Fixtures for the hosted editor tests.

The product package does not exist in the RED wave, so every product import
happens on first use inside a test body: a missing symbol then fails the test's
assertion (or the lazy import in its body), never a fixture or collection.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

TOKEN = "hosted-test-token"
FRAME_ANCESTOR = "http://localhost:8787"
CONTRACT_DIR = Path(__file__).resolve().parent / "contract"


class _LazyHostedClient:
    """A ``TestClient`` for ``create_hosted_app``, built on first request."""

    def __init__(self, settings: Any) -> None:
        self._settings = settings
        self._client: Any = None

    def _inner(self) -> Any:
        if self._client is None:
            from fastapi.testclient import TestClient

            from mergecraft.friend.hosted.server import create_hosted_app

            self._client = TestClient(
                create_hosted_app(self._settings()),
                base_url="http://editor",
            )
        return self._client

    def close(self) -> None:
        """Close the underlying client when it was created."""
        if self._client is not None:
            self._client.close()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner(), name)


@pytest.fixture
def hosted_settings(tmp_path: Path) -> Any:
    """Build the settings one hosted app is given; the two paths are never written."""

    def build() -> Any:
        from mergecraft.friend.hosted.server import HostedSettings

        return HostedSettings(
            token=TOKEN,
            frame_ancestor=FRAME_ANCESTOR,
            socket_path=tmp_path / "friend.sock",
            token_path=tmp_path / "token",
        )

    return build


@pytest.fixture
def hosted_client(hosted_settings: Any) -> Any:
    """A client over the hosted app, built on first request."""
    return _LazyHostedClient(hosted_settings)


@pytest.fixture
def hosted_auth() -> dict[str, str]:
    """The bearer header the host's proxy sends."""
    return {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def contract() -> Any:
    """Load one recorded contract JSON document by its path under ``contract/``."""

    def load(relative: str) -> Any:
        return json.loads((CONTRACT_DIR / relative).read_text(encoding="utf-8"))

    return load


def route_table(application: Any) -> list[tuple[list[str], str]]:
    """Return ``(methods, path)`` rows for *application*, include prefixes added."""
    rows: list[tuple[list[str], str]] = []

    def walk(routes: Any, prefix: str) -> None:
        for route in routes:
            context = getattr(route, "include_context", None)
            inner = getattr(route, "original_router", None)
            if inner is not None:
                walk(inner.routes, prefix + str(getattr(context, "prefix", "") or ""))
                continue
            methods = getattr(route, "methods", None)
            path = prefix + str(getattr(route, "path", "") or "")
            rows.append((["<mount>"], path) if methods is None else (sorted(methods), path))

    walk(application.routes, "")
    return sorted(rows, key=lambda item: (item[1], item[0]))
