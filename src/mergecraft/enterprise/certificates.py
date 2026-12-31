"""Custom CA and certificate handling for enterprise deployments (#381).

Exports:
    CustomCAError: Raised when a CA file is missing or invalid.
    default_ca_pem: Return the platform default CA certificates as PEM bytes.
    load_custom_ca: Load a PEM CA file and return an ssl.SSLContext.
"""

from __future__ import annotations

import ssl
from pathlib import Path

__all__ = [
    "CustomCAError",
    "default_ca_pem",
    "load_custom_ca",
]


class CustomCAError(Exception):
    """Raised when a CA certificate file is missing or cannot be loaded."""


def default_ca_pem() -> bytes:
    """Return the default trust-store certificates as PEM bytes.

    Reads the compiled-in OpenSSL CA file first (ignoring an ``SSL_CERT_FILE``
    override), then falls back to serialising the default context's loaded
    certificates. An empty result is returned only when the platform exposes no
    default CA material at all.
    """
    paths = ssl.get_default_verify_paths()
    for candidate in (paths.openssl_cafile, paths.cafile):
        if not candidate:
            continue
        try:
            data = Path(candidate).read_bytes()
        except OSError:
            continue
        if data.strip():
            return data
    context = ssl.create_default_context()
    ders = context.get_ca_certs(binary_form=True)
    if not ders:
        return b""
    return "".join(ssl.DER_cert_to_PEM_cert(der) for der in ders).encode("ascii")


def load_custom_ca(ca_path: Path) -> ssl.SSLContext:
    """Load a PEM-encoded CA certificate and return an :class:`ssl.SSLContext`.

    Args:
        ca_path: Path to the PEM CA file.

    Returns:
        An ``ssl.SSLContext`` with the CA loaded.

    Raises:
        CustomCAError: When the file is missing, unreadable or not a valid CA PEM.
    """
    try:
        is_file = ca_path.is_file()
    except OSError as exc:
        msg = f"CA certificate file could not be read: {ca_path} ({exc})"
        raise CustomCAError(msg) from exc
    if not is_file:
        msg = f"CA certificate file not found: {ca_path}"
        raise CustomCAError(msg)

    ctx = ssl.create_default_context()
    try:
        ctx.load_verify_locations(cafile=str(ca_path))
    except (OSError, ssl.SSLError) as exc:
        msg = f"CA PEM could not be loaded as a certificate authority: {exc}"
        raise CustomCAError(msg) from exc

    # Verify at least one CA was loaded.
    if not ctx.get_ca_certs():
        msg = "PEM file did not contain any usable CA certificates"
        raise CustomCAError(msg)

    return ctx
