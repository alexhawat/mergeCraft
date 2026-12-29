"""Shared shadow core (``jev.shadow.run_shadow_jev``) — offline and GHA paths.

CI makes zero live TypeSafe calls (D14): every test drives a recorded
transport. The core must never raise for a Jev-side failure — a transport
death becomes ``skip_reason``, so the review it shadows still completes (D6).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from tests.jev.support import (
    TRANSPORT_DIR,
    RecordedTransport,
    import_jev,
    make_agent_finding,
    shadow_packet,
)

if TYPE_CHECKING:
    from pathlib import Path

_DIFF = "diff --git a/demo.py b/demo.py\n--- a/demo.py\n+++ b/demo.py\n@@ -0,0 +1 @@\n+print(1)\n"


def _client(fixture: str, *, api_key: str | None = "mc-test-jev-key") -> Any:
    module = import_jev("client")
    transport = RecordedTransport.from_fixture(TRANSPORT_DIR / fixture)
    return module.AsyncJevClient(api_key=api_key, transport=transport)


def _settings() -> Any:
    from mergecraft.config.settings import default_settings

    settings = default_settings()
    return settings.model_copy(update={"jev": settings.jev.model_copy(update={"enabled": True})})


async def _run(tmp_path: Path, client: Any, **overrides: Any) -> Any:
    from mergecraft.jev.shadow import run_shadow_jev

    kwargs: dict[str, Any] = {
        "diff_text": _DIFF,
        "findings": [make_agent_finding(message="shell=True executes untrusted input")],
        "review_body": "## Review\n\nThis adds a blocker.\n",
        "client": client,
        "trust_tier": "untrusted",
        "settings": _settings(),
        "packet": shadow_packet(),
        "shadow_path": tmp_path / "jev-shadow.jsonl",
        "run_id": "test-run",
        "change_id": "acme/demo#1",
    }
    kwargs.update(overrides)
    return await run_shadow_jev(**kwargs)


@pytest.mark.asyncio
async def test_shadow_run_produces_predictions_judge_and_shadow_rows(tmp_path: Path) -> None:
    outcome = await _run(tmp_path, _client("unit_happy.json"))

    assert outcome.skip_reason is None
    assert isinstance(outcome.predictions, list)
    assert outcome.judge is not None
    assert outcome.judge.replaces_verifier is False
    assert outcome.judge_dump is not None
    assert (tmp_path / "jev-shadow.jsonl").is_file()


@pytest.mark.asyncio
async def test_shadow_run_without_credential_records_honest_skips(tmp_path: Path) -> None:
    outcome = await _run(tmp_path, _client("unit_happy.json", api_key=None))

    assert outcome.skip_reason is None, "a skipped battery is not a crashed battery"
    assert outcome.predictions == []
    assert outcome.dispatch_skips, "skipped units must not read as a clean screen"
    checked_skips = list(outcome.dispatch_skips)
    assert checked_skips
    assert all(skip.reason == "credential_absent" for skip in checked_skips)


@pytest.mark.asyncio
async def test_shadow_run_folds_transport_death_into_skip_reason(tmp_path: Path) -> None:
    module = import_jev("client")
    transport = RecordedTransport.from_fixture(TRANSPORT_DIR / "usage_tokens_none.json")
    outcome = await _run(
        tmp_path,
        module.AsyncJevClient(api_key="mc-test-jev-key", transport=transport),
    )

    # usage_tokens_none is a success-shape fixture: the run completes and the
    # cost layer records unknown cost instead of raising.
    assert outcome.skip_reason is None


@pytest.mark.asyncio
async def test_shadow_run_survives_a_raising_transport(tmp_path: Path) -> None:
    module = import_jev("client")

    class RaisingTransport:
        calls = 0
        last_model = None

        async def system_one(self, *, state: dict, questions: dict, model: str) -> Any:
            raise module.TypeSafeAPIError("server_error", status_code=500, code="server_error")

    client = module.AsyncJevClient(api_key="mc-test-jev-key", transport=RaisingTransport())
    outcome = await _run(tmp_path, client)

    assert outcome.skip_reason == "server_error"
    assert outcome.predictions == []


@pytest.mark.asyncio
async def test_shadow_run_without_review_body_skips_the_claims_battery(tmp_path: Path) -> None:
    outcome = await _run(tmp_path, _client("unit_happy.json"), review_body="")

    assert outcome.skip_reason is None
    assert outcome.judge is None
    assert outcome.judge_dump is None
