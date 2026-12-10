"""Environment loading for Langfuse bank CLI (never logs secrets)."""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import dotenv_values


def load_langfuse_credentials(*, env_file: Path | None = None) -> tuple[str, str, str]:
    """Read LANGFUSE_HOST, LANGFUSE_PUBLIC_KEY, LANGFUSE_SECRET_KEY."""
    values: dict[str, str | None] = {}
    if env_file is not None:
        values.update(dotenv_values(env_file))
    host = values.get("LANGFUSE_HOST") or os.environ.get("LANGFUSE_HOST")
    public_key = values.get("LANGFUSE_PUBLIC_KEY") or os.environ.get("LANGFUSE_PUBLIC_KEY")
    secret_key = values.get("LANGFUSE_SECRET_KEY") or os.environ.get("LANGFUSE_SECRET_KEY")
    missing = [
        name
        for name, val in (
            ("LANGFUSE_HOST", host),
            ("LANGFUSE_PUBLIC_KEY", public_key),
            ("LANGFUSE_SECRET_KEY", secret_key),
        )
        if not val
    ]
    if missing:
        msg = f"missing Langfuse credentials: {', '.join(missing)}"
        raise RuntimeError(msg)
    assert host and public_key and secret_key
    return host, public_key, secret_key


__all__ = ["load_langfuse_credentials"]
