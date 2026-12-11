"""Per-item environment pins for reproducible eval replay."""

from __future__ import annotations

from typing import Any


def build_env_block(
    *,
    repo_commit: str | None,
    relative_path: str,
    content_digest: str,
    fixture_hash: str | None,
    evaluator_version: str,
    model_snapshot: str = "structural-replay-keyless",
    seed: int = 0,
    tool_mock_recording: str | None = None,
) -> dict[str, Any]:
    """Construct the ``env`` block stored on each dataset item."""
    block: dict[str, Any] = {
        "repo_commit": repo_commit or "unknown",
        "relative_path": relative_path,
        "content_digest": content_digest,
        "evaluator_version": evaluator_version,
        "model_snapshot": model_snapshot,
        "seed": seed,
    }
    if fixture_hash is not None:
        block["fixture_hash"] = fixture_hash
    if tool_mock_recording is not None:
        block["tool_mock_recording"] = tool_mock_recording
    return block


__all__ = ["build_env_block"]
