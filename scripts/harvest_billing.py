#!/usr/bin/env python3
"""Read one UTC day's posted Terra costs for a project and API key from OpenAI."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

import httpx

from mergecraft.models import HARVEST_OPENAI_MODEL


def posted_costs(day: date, project: str, key_id: str, client: httpx.Client) -> dict[str, Decimal]:
    """Return only matching USD line items, preserving the provider's precision."""
    start = datetime.combine(day, time.min, tzinfo=UTC)
    params = [
        ("start_time", str(int(start.timestamp()))),
        ("end_time", str(int((start + timedelta(days=1)).timestamp()))),
        ("project_ids", project),
        ("group_by", "project_id"),
        ("group_by", "api_key_id"),
        ("group_by", "line_item"),
        ("limit", "1"),
    ]
    items: dict[str, Decimal] = {}
    seen: set[str] = set()
    while True:
        response = client.get("https://api.openai.com/v1/organization/costs", params=params)
        response.raise_for_status()
        page: Any = json.loads(response.content, parse_float=Decimal)
        for bucket in page["data"]:
            for row in bucket["results"]:
                if row["project_id"] != project or row["api_key_id"] != key_id:
                    continue
                item = row["line_item"]
                if not isinstance(item, str) or not re.search(
                    rf"(?<![\w-]){re.escape(HARVEST_OPENAI_MODEL)}(?![\w]|-[a-zA-Z])", item
                ):
                    continue
                amount = row["amount"]
                if amount["currency"].lower() != "usd":
                    raise ValueError("Unexpected currency in matching Costs row")
                items[item] = items.get(item, Decimal(0)) + Decimal(amount["value"])
        if not page["has_more"]:
            return items
        cursor = page["next_page"]
        if not isinstance(cursor, str) or not cursor or cursor in seen:
            raise ValueError("Invalid Costs API pagination")
        seen.add(cursor)
        params = [(k, v) for k, v in params if k != "page"] + [("page", cursor)]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--utc-date", type=date.fromisoformat, required=True)
    parser.add_argument("--project-id", required=True)
    parser.add_argument("--api-key-id", required=True, help="Key ID from billing, e.g. key_abc")
    args = parser.parse_args()
    credential = os.environ.get("OPENAI_ADMIN_KEY")
    if not credential:
        parser.exit(2, "Set OPENAI_ADMIN_KEY in your local environment for billing access.\n")
    try:
        with httpx.Client(headers={"Authorization": f"Bearer {credential}"}, timeout=30) as client:
            items = posted_costs(args.utc_date, args.project_id, args.api_key_id, client)
    except httpx.HTTPStatusError as exc:
        sys.stderr.write(f"OpenAI Costs API returned HTTP {exc.response.status_code}.\n")
        return 1
    except (httpx.RequestError, ValueError, KeyError, TypeError, ArithmeticError):
        sys.stderr.write("Unable to read complete USD billing data from the Costs API.\n")
        return 1
    if not items:
        sys.stderr.write("No matching posted billing rows. The harvest charge is unverified.\n")
        return 1
    print(
        json.dumps(
            {
                "utc_date": args.utc_date.isoformat(),
                "model": HARVEST_OPENAI_MODEL,
                "scope": "UTC day, project and API key",
                "source": "OpenAI Costs API",
                "line_items_usd": {k: str(v) for k, v in sorted(items.items())},
                "posted_total_usd": str(sum(items.values(), Decimal(0))),
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
