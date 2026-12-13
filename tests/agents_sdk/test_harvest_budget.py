"""The aggregate dollar cap is enforced before each billable text request."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from mergecraft.agents_sdk.harvest_budget import MIN_REQUEST_USD, budget_broker
from mergecraft.models import HARVEST_OPENAI_MODEL


def test_two_clients_share_one_reservation_and_cannot_change_model() -> None:
    forwarded: list[httpx.Request] = []

    def upstream(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/input_tokens"):
            return httpx.Response(200, json={"input_tokens": 1})
        forwarded.append(request)
        return httpx.Response(503)

    with budget_broker(
        MIN_REQUEST_USD, "upstream-only", transport=httpx.MockTransport(upstream)
    ) as env:
        url = f"http://127.0.0.1:{env['MERGECRAFT_AGENTS_SDK_HARVEST_PORT']}/v1/responses"
        headers = {"Authorization": f"Bearer {env['OPENAI_API_KEY']}"}
        body = {
            "model": HARVEST_OPENAI_MODEL,
            "input": [{"role": "user", "content": "Review this"}],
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
        if request.url.path.endswith("/input_tokens"):
            return httpx.Response(200, json={"input_tokens": 1})
        calls.append(request)
        return httpx.Response(
            200,
            json={"usage": {"prompt_tokens": 200, "completion_tokens": 30, "total_tokens": 230}},
        )

    with budget_broker(
        Decimal("0.098309"), "upstream-only", transport=httpx.MockTransport(upstream)
    ) as env:
        url = f"http://127.0.0.1:{env['MERGECRAFT_AGENTS_SDK_HARVEST_PORT']}/v1/responses"
        headers = {"Authorization": f"Bearer {env['OPENAI_API_KEY']}"}
        message = {"role": "user", "content": [{"type": "input_text", "text": "Review this"}]}
        body = {"model": HARVEST_OPENAI_MODEL, "input": [message]}
        for invalid in (
            {"input": []},
            {"input": [{"role": "user", "content": [{"type": "image_url"}]}]},
            {"input": [{"role": "user", "content": 1}]},
            {"input": [{"type": "item_reference", "id": "unbounded"}]},
            {"tools": [{"type": "web_search"}]},
        ):
            assert httpx.post(url, headers=headers, json={**body, **invalid}).status_code == 400
        assert not calls
        assert httpx.post(url, headers=headers, json=body).status_code == 200
        assert httpx.post(url, headers=headers, json=body).status_code == 200
        assert httpx.post(url, headers=headers, json=body).status_code == 402
    assert len(calls) == 2


@pytest.mark.parametrize("cap", ["0.0001", "NaN", "Infinity"])
def test_invalid_allowance_cannot_start_a_broker(cap: str) -> None:
    with pytest.raises(ValueError, match="Budget"), budget_broker(Decimal(cap), "unused"):
        pytest.fail("invalid allowance was accepted")


def test_count_failure_sends_no_generation_request() -> None:
    seen = []

    def upstream(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        return httpx.Response(400, json={"error": {"code": "invalid_value"}})

    with budget_broker(Decimal("1"), "parent", transport=httpx.MockTransport(upstream)) as env:
        result = httpx.post(
            f"http://127.0.0.1:{env['MERGECRAFT_AGENTS_SDK_HARVEST_PORT']}/v1/responses",
            headers={"Authorization": f"Bearer {env['OPENAI_API_KEY']}"},
            json={"model": HARVEST_OPENAI_MODEL, "input": [{"role": "user", "content": "Hello"}]},
        )
    assert result.status_code == 502
    assert seen == ["/v1/responses/input_tokens"]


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


@pytest.mark.parametrize(
    ("details", "outcome", "expected"),
    [
        ({"cached_tokens": 40, "cache_write_tokens": 20}, "metered", "0.000258"),
        ({"cached_tokens": 40}, "partial_usage", "0.000278"),
    ],
)
def test_unused_allowance_funds_next_call_and_receipt_survives(
    tmp_path: Path,
    details: dict[str, int],
    outcome: str,
    expected: str,
) -> None:
    cap = Decimal("0.001")
    path = tmp_path / "accounting" / "usage.json"

    def upstream(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/input_tokens"):
            return httpx.Response(200, json={"input_tokens": 100})
        assert json.loads(path.read_text())["requests"][-1]["outcome"] == "pending"
        return httpx.Response(
            200,
            headers={"x-request-id": "req_test"},
            json={
                "id": "resp_test",
                "output": ["private output"],
                "usage": {
                    "input_tokens": 100,
                    "output_tokens": 10,
                    "total_tokens": 110,
                    "input_tokens_details": details,
                },
            },
        )

    with budget_broker(
        cap, "test-secret", transport=httpx.MockTransport(upstream), ledger_path=path
    ) as env:
        results = [
            httpx.post(
                f"http://127.0.0.1:{env['MERGECRAFT_AGENTS_SDK_HARVEST_PORT']}/v1/responses",
                headers={"Authorization": f"Bearer {env['OPENAI_API_KEY']}"},
                json={"model": HARVEST_OPENAI_MODEL, "input": [{"content": "private input"}]},
            ).status_code
            for _ in range(2)
        ]
    assert results == [200, 200]
    ledger = json.loads(path.read_text())
    assert Decimal(ledger["remaining_usd"]) == cap - 2 * Decimal(expected)
    assert [r["outcome"] for r in ledger["requests"]] == [outcome, outcome]
    assert ledger["requests"][0]["max_output_tokens"] == 62
    assert ledger["requests"][1]["request_id"] == "req_test"
    assert ledger["requests"][1]["response_id"] == "resp_test"
    assert "private" not in path.read_text()
    assert "test-secret" not in path.read_text()


def test_definitive_validation_error_releases_its_allowance() -> None:
    from mergecraft.agents_sdk.harvest_budget import _settle

    entry = {}
    assert _settle(httpx.Response(400, json={"error": {"code": "unsupported_value"}}), entry) == 0
    assert entry["outcome"] == "rejected_before_generation"
    assert _settle(httpx.Response(400, json={"error": {"code": "other"}}), {}) is None
