from datetime import date
from decimal import Decimal

import httpx
from scripts.harvest_billing import posted_costs


def test_posted_totals_paginate_and_exclude_unrelated_spend() -> None:
    def upstream(request: httpx.Request) -> httpx.Response:
        query = request.url.params
        assert query.get_list("group_by") == ["project_id", "api_key_id", "line_item"]
        assert query["project_ids"] == "proj_a"
        assert int(query["end_time"]) - int(query["start_time"]) == 86400
        last = query.get("page") == "next"
        row = {
            "project_id": "proj_a",
            "api_key_id": "key_a",
            "line_item": "gpt-5.6-terra, output_tokens",
            "amount": {"currency": "usd", "value": 0.00012345},
        }
        return httpx.Response(
            200,
            json={
                "has_more": not last,
                "next_page": None if last else "next",
                "data": [
                    {
                        "results": [
                            row,
                            {**row, "project_id": "other"},
                            {**row, "api_key_id": None},
                            {**row, "line_item": "gpt-5.6-sol, input_tokens"},
                        ]
                    }
                ],
            },
        )

    with httpx.Client(transport=httpx.MockTransport(upstream)) as client:
        assert posted_costs(date(2026, 11, 30), "proj_a", "key_a", client) == {
            "gpt-5.6-terra, output_tokens": Decimal("0.00024690")
        }
