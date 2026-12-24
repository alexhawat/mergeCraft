"""Tokens are revoked while the CA bundle exists, and its variables are restored.

A local TLS server signed by a private CA stands in for the GitHub API: a
request reaches it only when the client trusts the configured CA.
"""

from __future__ import annotations

import os
import ssl
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import TYPE_CHECKING

import httpx
import pytest

from mergecraft.utils.git_hardening import managed_git_ssl_cainfo
from mergecraft.utils.git_setup import cleanup_temp_directory
from mergecraft.utils.token import revoke_installation_token
from tests.enterprise.test_ca_file_git import (
    _SERVER_EXT,
    _bind_ca,
    _isolated_ca_env,
    _mint_single_ca,
    _sign_csr,
    _write_ca_key_cert,
)
from tests.support.run_main_harness import FakeTokenRef, run_main_for_test

if TYPE_CHECKING:
    from collections.abc import Iterator

_BOUND_NAMES = ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "GIT_SSL_CAINFO", "NODE_EXTRA_CA_CERTS")


@contextmanager
def _api_server(tmp_path: Path) -> Iterator[tuple[str, Path, list[str]]]:
    """Serve ``DELETE`` over TLS; yield the address, the CA file and the paths seen."""
    seen: list[str] = []
    ca_key, ca_cert = _write_ca_key_cert(tmp_path, "private-ca")
    key, cert, _csr = _sign_csr(
        tmp_path, name="server", ca_cert=ca_cert, ca_key=ca_key, ca_ext=_SERVER_EXT
    )

    class _Handler(BaseHTTPRequestHandler):
        def do_DELETE(self) -> None:
            seen.append(self.path)
            self.send_response(204)
            self.end_headers()

        def log_message(self, _format: str, *args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(certfile=str(cert), keyfile=str(key))
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"https://127.0.0.1:{server.server_address[1]}", ca_cert, seen
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.mark.xfail(reason="green after W4", strict=True)
async def test_a_run_revokes_its_token_through_the_configured_ca(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def revoke(self: FakeTokenRef) -> None:
        self.closed = True
        await revoke_installation_token("placeholder")

    monkeypatch.setattr(FakeTokenRef, "aclose", revoke)
    certs = tmp_path / "certs"
    certs.mkdir()
    run = tmp_path / "run"
    run.mkdir()
    with _isolated_ca_env(), _api_server(certs) as (address, ca_cert, seen):
        _bind_ca(ca_cert)

        rec = await run_main_for_test(
            monkeypatch=monkeypatch,
            tmp_path=run,
            env={"GITHUB_API_URL": address, "NO_PROXY": "127.0.0.1"},
        )

        assert rec.result is not None, rec.raised
        assert rec.result.success, rec.result.error
        assert seen == ["/installation/token"]
        assert managed_git_ssl_cainfo() is None
        assert [name for name in _BOUND_NAMES if name in os.environ] == []


@pytest.mark.parametrize("bindings", [1, 2])
@pytest.mark.xfail(reason="green after W4", strict=True)
def test_removing_the_bundle_restores_the_previous_variables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bindings: int
) -> None:
    with _isolated_ca_env():
        ca_path = tmp_path / "ca.pem"
        _mint_single_ca(ca_path)
        monkeypatch.setenv("REQUESTS_CA_BUNDLE", "/earlier/requests.pem")
        monkeypatch.setenv("NODE_EXTRA_CA_CERTS", "/earlier/node.pem")
        for _ in range(bindings):
            _bind_ca(ca_path)
        assert os.environ["NODE_EXTRA_CA_CERTS"] == str(ca_path)

        cleanup_temp_directory()

        assert {name: os.environ.get(name) for name in _BOUND_NAMES} == {
            "SSL_CERT_FILE": None,
            "REQUESTS_CA_BUNDLE": "/earlier/requests.pem",
            "GIT_SSL_CAINFO": None,
            "NODE_EXTRA_CA_CERTS": "/earlier/node.pem",
        }
        assert managed_git_ssl_cainfo() is None


@pytest.mark.xfail(reason="green after W4", strict=True)
def test_a_client_created_after_cleanup_uses_the_default_trust_store(tmp_path: Path) -> None:
    with _isolated_ca_env():
        ca_path = tmp_path / "ca.pem"
        _mint_single_ca(ca_path)
        _bind_ca(ca_path)
        cleanup_temp_directory()

        failure: Exception | None = None
        try:
            httpx.Client().close()
        except OSError as exc:
            failure = exc

        assert failure is None


@pytest.mark.xfail(reason="green after W4", strict=True)
def test_cleanup_keeps_a_variable_set_after_the_binding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _isolated_ca_env():
        ca_path = tmp_path / "ca.pem"
        _mint_single_ca(ca_path)
        _bind_ca(ca_path)
        monkeypatch.setenv("REQUESTS_CA_BUNDLE", "/later/requests.pem")

        cleanup_temp_directory()

        assert os.environ.get("REQUESTS_CA_BUNDLE") == "/later/requests.pem"
        assert "SSL_CERT_FILE" not in os.environ
