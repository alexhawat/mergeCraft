"""The aggregate dollar cap is enforced before each billable text request."""

from __future__ import annotations

from decimal import Decimal

import httpx

from mergecraft.agents_sdk.harvest_budget import budget_broker
from mergecraft.models import HARVEST_OPENAI_MODEL


def test_two_clients_share_one_reservation_and_cannot_change_model() -> None:
    forwarded: list[httpx.Request] = []

    def upstream(request: httpx.Request) -> httpx.Response:
        forwarded.append(request)
        return httpx.Response(503)

    with budget_broker(
        Decimal("0.05"), "upstream-only", transport=httpx.MockTransport(upstream)
    ) as env:
        url = f"http://127.0.0.1:{env['MERGECRAFT_AGENTS_SDK_HARVEST_PORT']}/v1/chat/completions"
        headers = {"Authorization": f"Bearer {env['OPENAI_API_KEY']}"}
        body = {
            "model": HARVEST_OPENAI_MODEL,
            "messages": [{"role": "user", "content": "Review this"}],
        }
        assert httpx.post(url, json=body).status_code == 403
        assert httpx.post(url, headers=headers, json={**body, "model": "other"}).status_code == 400
        assert httpx.post(url, headers=headers, json=body).status_code == 503
        assert httpx.post(url, headers=headers, json=body).status_code == 402
    assert len(forwarded) == 1
    assert forwarded[0].headers["Authorization"] == "Bearer upstream-only"
