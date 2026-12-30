"""Enterprise ``caFile`` reaches git through a generated CA bundle (D7, D8).

Local HTTPS fixtures serve a dumb-HTTP git repository: one signed directly by a
private CA, one with a public-style root -> intermediate -> leaf chain. Git must
clone or list refs through the product's hardened git call, the generated bundle
must keep the default trust store plus the configured CA, Node keeps the
configured file alone, and an unreadable file is a configuration error. RED
until W5 wires the bundle and GIT_SSL_CAINFO through the hardened environment.
"""

from __future__ import annotations

import functools
import os
import ssl
import stat
import subprocess
import threading
from contextlib import contextmanager
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

if TYPE_CHECKING:
    from collections.abc import Iterator

_ENV_NAMES = (
    "SSL_CERT_FILE",
    "REQUESTS_CA_BUNDLE",
    "NODE_EXTRA_CA_CERTS",
    "GIT_SSL_CAINFO",
    "MERGECRAFT_TEMP_DIR",
)


@contextmanager
def _isolated_ca_env() -> Iterator[None]:
    saved = {name: os.environ.get(name) for name in _ENV_NAMES}
    for name in _ENV_NAMES:
        os.environ.pop(name, None)
    try:
        yield
    finally:
        from mergecraft.enterprise.runtime import reset_enterprise_runtime
        from mergecraft.utils.git_setup import cleanup_temp_directory

        reset_enterprise_runtime()
        cleanup_temp_directory()
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def _openssl(*args: str) -> None:
    result = subprocess.run(
        ["openssl", *args],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        pytest.fail(f"openssl failed: {result.stderr}")


def _write_ca_key_cert(tmp: Path, stem: str) -> tuple[Path, Path]:
    key = tmp / f"{stem}.key"
    cert = tmp / f"{stem}.pem"
    _openssl(
        "req",
        "-x509",
        "-newkey",
        "rsa:2048",
        "-nodes",
        "-keyout",
        str(key),
        "-out",
        str(cert),
        "-days",
        "2",
        "-subj",
        f"/CN={stem}",
        "-addext",
        "basicConstraints=critical,CA:TRUE",
        "-addext",
        "keyUsage=critical,keyCertSign,cRLSign",
        "-addext",
        "subjectKeyIdentifier=hash",
    )
    return key, cert


def _sign_csr(
    tmp: Path,
    *,
    name: str,
    ca_cert: Path,
    ca_key: Path,
    ca_ext: str,
    subject: str = "/CN=127.0.0.1",
) -> tuple[Path, Path, Path]:
    key = tmp / f"{name}.key"
    csr = tmp / f"{name}.csr"
    cert = tmp / f"{name}.pem"
    ext = tmp / f"{name}.ext"
    _openssl(
        "req",
        "-newkey",
        "rsa:2048",
        "-nodes",
        "-keyout",
        str(key),
        "-out",
        str(csr),
        "-subj",
        subject,
    )
    # Strict TLS clients require the issuer key ID even when the local
    # OpenSSL configuration does not add these extensions by default.
    ext.write_text(
        ca_ext + "subjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid:always\n",
        encoding="utf-8",
    )
    _openssl(
        "x509",
        "-req",
        "-in",
        str(csr),
        "-CA",
        str(ca_cert),
        "-CAkey",
        str(ca_key),
        "-CAcreateserial",
        "-out",
        str(cert),
        "-days",
        "2",
        "-extfile",
        str(ext),
    )
    return key, cert, csr


_CA_EXT = "basicConstraints=critical,CA:TRUE,pathlen:0\nkeyUsage=critical,keyCertSign,cRLSign\n"
_SERVER_EXT = (
    "basicConstraints=critical,CA:FALSE\n"
    "keyUsage=critical,digitalSignature,keyEncipherment\n"
    "extendedKeyUsage=serverAuth\n"
    "subjectAltName=IP:127.0.0.1,DNS:localhost\n"
)


@contextmanager
def _git_tls_server(tmp_path: Path, chain: str) -> Iterator[tuple[str, Path]]:
    """Serve a small dumb-HTTP git repo over HTTPS; yield ``(url, ca_file)``."""
    certs = tmp_path / "certs"
    certs.mkdir()
    if chain == "private":
        ca_key, ca_cert = _write_ca_key_cert(certs, "private-ca")
        server_key, server_cert, _csr = _sign_csr(
            certs,
            name="server",
            ca_cert=ca_cert,
            ca_key=ca_key,
            ca_ext=_SERVER_EXT,
        )
        chain_file = server_cert
    else:
        root_key, root_cert = _write_ca_key_cert(certs, "root-ca")
        int_key, int_cert, _int_csr = _sign_csr(
            certs,
            name="intermediate",
            ca_cert=root_cert,
            ca_key=root_key,
            ca_ext=_CA_EXT,
            subject="/CN=mergecraft-intermediate",
        )
        server_key, server_cert, _server_csr = _sign_csr(
            certs,
            name="server",
            ca_cert=int_cert,
            ca_key=int_key,
            ca_ext=_SERVER_EXT,
        )
        root_cert = root_cert
        # The server sends leaf + intermediate, like a public TLS chain.
        chain_file = certs / "fullchain.pem"
        chain_file.write_text(
            server_cert.read_text(encoding="utf-8") + int_cert.read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        ca_cert = root_cert

    work = tmp_path / "work"
    work.mkdir()
    for args in (
        ["init", "-q"],
        ["config", "user.email", "test@example.invalid"],
        ["config", "user.name", "Test"],
    ):
        subprocess.run(["git", *args], cwd=work, check=True, capture_output=True)
    (work / "README.md").write_text("fixture\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=work, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-qm", "fixture"], cwd=work, check=True, capture_output=True)
    serve_root = tmp_path / "serve"
    serve_root.mkdir()
    bare = serve_root / "repo.git"
    subprocess.run(
        ["git", "clone", "-q", "--bare", str(work), str(bare)],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "--git-dir", str(bare), "update-server-info"],
        check=True,
        capture_output=True,
    )

    class _Handler(SimpleHTTPRequestHandler):
        def log_message(self, _format: str, *args: Any) -> None:
            return

    server = ThreadingHTTPServer(
        ("127.0.0.1", 0),
        functools.partial(_Handler, directory=str(serve_root)),
    )
    port = server.server_address[1]
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(certfile=str(chain_file), keyfile=str(server_key))
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"https://127.0.0.1:{port}/repo.git", ca_cert
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _mint_single_ca(path: Path) -> None:
    key, cert = _write_ca_key_cert(path.parent, f"{path.stem}-mint")
    path.write_bytes(cert.read_bytes())
    key.unlink(missing_ok=True)
    cert.unlink(missing_ok=True)


def _sticky_root_directory(path: Path) -> bool:
    info = path.stat()
    return bool(info.st_mode & stat.S_ISVTX) and info.st_uid == 0


def _group_or_other_writable(path: Path) -> bool:
    return bool(path.stat().st_mode & (stat.S_IWGRP | stat.S_IWOTH))


def _assert_protected_parent_chain(bundle: Path) -> None:
    """The bundle's directory and every non-sticky ancestor reject agent writes."""
    bundle_dir = bundle.parent
    info = bundle_dir.stat()
    assert info.st_uid == os.geteuid()
    assert stat.S_IMODE(info.st_mode) == 0o755
    assert not info.st_mode & (stat.S_IWGRP | stat.S_IWOTH)
    ancestors = [
        ancestor
        for ancestor in bundle_dir.parents
        if ancestor != Path(ancestor.anchor) and not _sticky_root_directory(ancestor)
    ]
    offenders = [str(ancestor) for ancestor in ancestors if _group_or_other_writable(ancestor)]
    assert offenders == []


@pytest.mark.parametrize("chain", ["private", "public-style"])
def test_git_trusts_a_host_signed_by_the_configured_ca(tmp_path: Path, chain: str) -> None:
    from mergecraft.enterprise.controls import EnterpriseSettings
    from mergecraft.enterprise.runtime import bind_enterprise_from_settings
    from mergecraft.utils.git_hardening import run_hardened_git
    from mergecraft.utils.git_setup import create_temp_directory

    with _isolated_ca_env(), _git_tls_server(tmp_path, chain) as (url, ca_cert):
        default_count = len(ssl.create_default_context().get_ca_certs())
        run_temp = Path(create_temp_directory())
        # Simulate the Action's dropped-UID agent-owned temp directory.
        run_temp.chmod(0o777)
        bind_enterprise_from_settings(EnterpriseSettings.model_validate({"caFile": str(ca_cert)}))

        ssl_cert = Path(os.environ.get("SSL_CERT_FILE", ""))
        bundle = os.environ.get("GIT_SSL_CAINFO")
        assert bundle, "GIT_SSL_CAINFO must point at the generated bundle"
        assert str(ssl_cert) == bundle
        assert os.environ.get("REQUESTS_CA_BUNDLE") == bundle
        assert os.environ.get("NODE_EXTRA_CA_CERTS") == str(ca_cert)
        assert ssl_cert != ca_cert
        assert run_temp not in ssl_cert.resolve().parents
        _assert_protected_parent_chain(ssl_cert)
        assert ssl_cert.stat().st_mode & stat.S_IROTH
        loaded = ssl.create_default_context(cafile=bundle)
        assert len(loaded.get_ca_certs()) > default_count

        result = run_hardened_git(["ls-remote", url], cwd=str(tmp_path), timeout=20)
        assert result.returncode == 0, result.stderr
        assert "refs/heads/" in result.stdout


def test_hardened_git_env_drops_ambient_git_ssl_cainfo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from mergecraft.utils.git_hardening import hardened_git_env

    monkeypatch.setenv("GIT_SSL_CAINFO", "/tmp/not-from-enterprise.pem")

    assert "GIT_SSL_CAINFO" not in hardened_git_env()


def test_ca_bundle_lives_in_the_run_temp_dir_and_is_removed_at_the_end(
    tmp_path: Path,
) -> None:
    from mergecraft.enterprise.controls import EnterpriseSettings
    from mergecraft.enterprise.runtime import bind_enterprise_from_settings
    from mergecraft.utils.git_setup import cleanup_temp_directory, create_temp_directory

    with _isolated_ca_env():
        ca_path = tmp_path / "ca.pem"
        _mint_single_ca(ca_path)
        run_temp = Path(create_temp_directory())
        # Simulate the Action's dropped-UID agent-owned temp directory.
        run_temp.chmod(0o777)
        bind_enterprise_from_settings(EnterpriseSettings.model_validate({"caFile": str(ca_path)}))
        bundle = Path(os.environ.get("SSL_CERT_FILE", ""))
        assert bundle.exists(), "the generated bundle must exist while the run is bound"
        assert bundle != ca_path
        assert run_temp not in bundle.resolve().parents
        bundle_dir = bundle.parent
        assert bundle_dir != run_temp, "the bundle needs its own protected directory"
        _assert_protected_parent_chain(bundle)
        directory_stat = bundle_dir.stat()
        assert stat.S_IMODE(directory_stat.st_mode) == 0o755
        assert not directory_stat.st_mode & (stat.S_IWGRP | stat.S_IWOTH)
        assert directory_stat.st_uid == os.geteuid()

        cleanup_temp_directory()

        assert not bundle.exists(), "the generated bundle must be removed at the end"
        assert not bundle_dir.exists(), "the protected bundle directory must be removed too"
        assert not run_temp.exists()


@pytest.mark.parametrize("ambient", [0o077, 0o000])
def test_bundle_directory_mode_does_not_depend_on_the_umask(tmp_path: Path, ambient: int) -> None:
    from mergecraft.enterprise.runtime import _create_bundle_dir

    previous = os.umask(ambient)
    try:
        first = _create_bundle_dir(tmp_path)
        second = _create_bundle_dir(tmp_path)
        after = os.umask(ambient)
    finally:
        os.umask(previous)

    assert after == ambient, "the caller's umask must be restored"
    assert first != second
    assert stat.S_IMODE(first.stat().st_mode) == 0o755
    assert stat.S_IMODE(second.stat().st_mode) == 0o755


def test_bundle_directory_never_adopts_an_existing_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mergecraft.enterprise import runtime

    monkeypatch.setattr(runtime.secrets, "token_hex", lambda _size: "taken")
    existing = tmp_path / "mergecraft-ca-taken"
    existing.mkdir()

    with pytest.raises(FileExistsError, match="mergecraft-ca-taken"):
        runtime._create_bundle_dir(tmp_path)


def test_an_unreadable_ca_file_is_a_configuration_error(tmp_path: Path) -> None:
    from mergecraft.enterprise.certificates import CustomCAError
    from mergecraft.enterprise.controls import EnterpriseSettings
    from mergecraft.enterprise.runtime import bind_enterprise_from_settings

    with _isolated_ca_env():
        missing = tmp_path / "missing-ca.pem"
        with pytest.raises(CustomCAError):
            bind_enterprise_from_settings(
                EnterpriseSettings.model_validate({"caFile": str(missing)})
            )


def test_a_permission_denied_ca_file_is_a_configuration_error(tmp_path: Path) -> None:
    from mergecraft.enterprise.certificates import CustomCAError
    from mergecraft.enterprise.controls import EnterpriseSettings
    from mergecraft.enterprise.runtime import bind_enterprise_from_settings

    with _isolated_ca_env():
        unreadable = tmp_path / "unreadable-ca.pem"
        _mint_single_ca(unreadable)
        unreadable.chmod(0)
        if os.geteuid() == 0:
            pytest.skip("root can read a mode-000 file")
        caught: BaseException | None = None
        try:
            bind_enterprise_from_settings(
                EnterpriseSettings.model_validate({"caFile": str(unreadable)})
            )
        except BaseException as exc:
            caught = exc
        finally:
            unreadable.chmod(0o600)

        assert isinstance(caught, CustomCAError), repr(caught)


def _bind_ca(ca_path: Path) -> None:
    from mergecraft.enterprise.controls import EnterpriseSettings
    from mergecraft.enterprise.runtime import bind_enterprise_from_settings

    bind_enterprise_from_settings(EnterpriseSettings.model_validate({"caFile": str(ca_path)}))


@pytest.mark.parametrize("parent_state", ["missing", "not-sticky", "not-root-owned"])
def test_a_privileged_run_refuses_an_unprotected_bundle_parent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, parent_state: str
) -> None:
    """With a dropped-UID agent, no safe directory means no CA binding at all."""
    from mergecraft.enterprise import runtime
    from mergecraft.enterprise.certificates import CustomCAError

    if os.geteuid() == 0 and parent_state == "not-root-owned":
        pytest.skip("a directory this test creates as root is root-owned")
    parent = tmp_path / "parent"
    if parent_state != "missing":
        parent.mkdir()
        parent.chmod(0o1777 if parent_state == "not-root-owned" else 0o777)
    with _isolated_ca_env():
        ca_path = tmp_path / "ca.pem"
        _mint_single_ca(ca_path)
        monkeypatch.setattr(runtime, "_PROTECTED_PARENT", parent)
        monkeypatch.setattr(runtime, "_is_privileged", lambda: True)
        with pytest.raises(CustomCAError):
            _bind_ca(ca_path)
        assert "SSL_CERT_FILE" not in os.environ
        assert "GIT_SSL_CAINFO" not in os.environ
        leftovers = list(parent.iterdir()) if parent.exists() else []
        assert leftovers == []


def test_an_unprivileged_run_keeps_its_temp_directory_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without a dropped UID nothing is handed over, so the fallback stays."""
    from mergecraft.enterprise import runtime

    with _isolated_ca_env():
        ca_path = tmp_path / "ca.pem"
        _mint_single_ca(ca_path)
        monkeypatch.setattr(runtime, "_PROTECTED_PARENT", tmp_path / "missing")
        monkeypatch.setattr(runtime, "_is_privileged", lambda: False)
        _bind_ca(ca_path)
        bundle = Path(os.environ["SSL_CERT_FILE"])
        assert bundle.is_file()


def test_a_bundle_that_cannot_be_written_is_a_configuration_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mergecraft.enterprise import runtime
    from mergecraft.enterprise.certificates import CustomCAError

    def refuse(_parent: Path) -> Path:
        raise PermissionError("read-only file system")

    with _isolated_ca_env():
        ca_path = tmp_path / "ca.pem"
        _mint_single_ca(ca_path)
        monkeypatch.setattr(runtime, "_create_bundle_dir", refuse)
        with pytest.raises(CustomCAError):
            _bind_ca(ca_path)
        assert "SSL_CERT_FILE" not in os.environ


def test_a_ca_error_ends_the_run_as_a_configuration_error() -> None:
    from mergecraft.enterprise.certificates import CustomCAError
    from mergecraft.main import RunOutcome, _classify_error_outcome

    assert _classify_error_outcome(CustomCAError("unusable CA file")) is (
        RunOutcome.configuration_error
    )


def test_the_bundle_is_removed_at_exit_without_a_run_temp_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Binding a CA registers the exit cleanup itself."""
    from mergecraft.utils import git_setup

    registered: list[object] = []
    with _isolated_ca_env():
        ca_path = tmp_path / "ca.pem"
        _mint_single_ca(ca_path)
        monkeypatch.setattr(git_setup, "_atexit_registered", False)
        monkeypatch.setattr(git_setup.atexit, "register", registered.append)
        _bind_ca(ca_path)
        bundle = Path(os.environ["SSL_CERT_FILE"])
        assert git_setup.cleanup_temp_directory in registered

        git_setup.cleanup_temp_directory()

        assert not bundle.exists()
        assert not bundle.parent.exists()
