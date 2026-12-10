"""Content digests for bank items (independent of evaluator version)."""

from __future__ import annotations

import hashlib
from typing import Final

EVALUATOR_VERSION_KEY: Final[str] = "evaluator_version"


def content_digest(raw: bytes) -> str:
    """SHA-256 hex digest of the case file bytes."""
    return hashlib.sha256(raw).hexdigest()


def evaluator_digest_inputs(*, body_digest: str, evaluator_version: str) -> dict[str, str]:
    """Inputs that hash together for experiment lineage — body digest excludes evaluator."""
    return {"body_sha256": body_digest, EVALUATOR_VERSION_KEY: evaluator_version}


def experiment_item_digest(inputs: dict[str, str]) -> str:
    """Digest over evaluator inputs; changing only ``evaluator_version`` changes this."""
    ordered = "|".join(f"{key}={inputs[key]}" for key in sorted(inputs))
    return hashlib.sha256(ordered.encode("utf-8")).hexdigest()


__all__ = [
    "EVALUATOR_VERSION_KEY",
    "content_digest",
    "evaluator_digest_inputs",
    "experiment_item_digest",
]
