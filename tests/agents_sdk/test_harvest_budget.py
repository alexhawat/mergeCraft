"""The aggregate dollar cap is enforced before each billable text request."""

from __future__ import annotations

from decimal import Decimal

import httpx
import pytest

from mergecraft.agents_sdk.harvest_budget import REQUEST_USD, budget_broker
from mergecraft.models import HARVEST_OPENAI_MODEL


def test_two_clients_share_one_reservation_and_cannot_change_model() -> None:
    forwarded: list[httpx.Request] = []

    def upstream(request: httpx.Request) -> httpx.Response:
        forwarded.append(request)
        return httpx.Response(503)

    with budget_broker(
        REQUEST_USD, "upstream-only", transport=httpx.MockTransport(upstream)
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


def test_non_text_and_hosted_tools_cannot_consume_the_text_allowance() -> None:
    calls = []

    def upstream(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(
            200,
            json={"usage": {"prompt_tokens": 200, "completion_tokens": 30, "total_tokens": 230}},
        )

    with budget_broker(
        REQUEST_USD + Decimal("0.00077"), "upstream-only", transport=httpx.MockTransport(upstream)
    ) as env:
        url = f"http://127.0.0.1:{env['MERGECRAFT_AGENTS_SDK_HARVEST_PORT']}/v1/chat/completions"
        headers = {"Authorization": f"Bearer {env['OPENAI_API_KEY']}"}
        message = {"role": "user", "content": [{"type": "text", "text": "Review this"}]}
        body = {"model": HARVEST_OPENAI_MODEL, "messages": [message]}
        for invalid in (
            {"messages": []},
            {"messages": [{"role": "user", "content": [{"type": "image_url"}]}]},
            {"messages": [{"role": "user", "content": 1}]},
            {"messages": [{**message, "audio": {}}]},
            {"tools": [{"type": "web_search"}]},
        ):
            assert httpx.post(url, headers=headers, json={**body, **invalid}).status_code == 400
        assert not calls
        assert httpx.post(url, headers=headers, json=body).status_code == 200
        assert httpx.post(url, headers=headers, json=body).status_code == 200
        assert httpx.post(url, headers=headers, json=body).status_code == 402
    assert len(calls) == 2


@pytest.mark.parametrize("cap", ["0.02", "NaN", "Infinity"])
def test_invalid_allowance_cannot_start_a_broker(cap: str) -> None:
    with pytest.raises(ValueError, match="Budget"), budget_broker(Decimal(cap), "unused"):
        pytest.fail("invalid allowance was accepted")


def test_settles_valid_usage_and_preserves_unaccounted_reservations() -> None:
    usage = {"prompt_tokens": 1_000_000, "completion_tokens": 4000, "total_tokens": 1_004_000}
    from mergecraft.agents_sdk.harvest_budget import _unused_reservation

    assert _unused_reservation(httpx.Response(200, json={"usage": usage})) == REQUEST_USD - Decimal(
        "2.536"
    )
    for invalid in ({}, {**usage, "total_tokens": 0}, {**usage, "prompt_tokens": -1}):
        assert _unused_reservation(httpx.Response(200, json={"usage": invalid})) == 0


def test_provider_diagnostic_only_emits_recognized_fields() -> None:
    from mergecraft.agents_sdk.harvest_budget import _provider_error

    body = {
        "code": "invalid_function_parameters",
        "param": "tools[2].function.parameters",
        "message": "Invalid schema: private input",
    }
    assert _provider_error(httpx.Response(400, json={"error": body})) == (
        "OpenAI HTTP 400, code=invalid_function_parameters, param=tools[2].function.parameters, reason=invalid schema"
    )
    for response in (
        httpx.Response(502, text="private input"),
        httpx.Response(
            400, json={"error": {"code": "private", "param": "tools.private", "message": "private"}}
        ),
    ):
        assert "private" not in _provider_error(response)
