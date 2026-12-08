"""HostedGuard: check order, exact token comparison and refusal shape.

Marked RED for the wave that builds the guard.
"""

from __future__ import annotations

from typing import Any

import pytest

from mergecraft.friend.guard import MAX_BODY_BYTES

pytestmark = pytest.mark.xfail(reason="green after W2", strict=True)


def test_head_on_a_static_path_needs_no_token(hosted_client: Any) -> None:
    response = hosted_client.head("/app.css")
    assert response.status_code == 200


def test_options_on_a_static_path_is_405(hosted_client: Any) -> None:
    response = hosted_client.options("/app.css")
    assert response.status_code == 405
    assert response.json()["error"]["code"] == "method-not-allowed"


def test_json_content_type_with_a_charset_is_accepted(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    # The guard passes the request on (a route miss, 404/405) rather than
    # refusing it with 415, so it read the body and accepted the content type.
    response = hosted_client.post(
        "/api/hosted/no-such-route",
        content=b'{"configText": null}',
        headers={**hosted_auth, "content-type": "application/json; charset=utf-8"},
    )
    assert response.status_code in {404, 405}


def test_a_body_at_the_size_limit_is_not_refused_for_size(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    # A JSON body of exactly the limit is not "too large": the route answers it.
    head = b'{"configText": null}'
    payload = head + b" " * (MAX_BODY_BYTES - len(head))
    assert len(payload) == MAX_BODY_BYTES
    response = hosted_client.post(
        "/api/hosted/check",
        content=payload,
        headers={**hosted_auth, "content-type": "application/json"},
    )
    assert response.status_code != 413


def test_token_compared_exactly(hosted_client: Any) -> None:
    for header in (
        "Bearer  hosted-test-token",
        "Bearer hosted-test-token ",
        "bearer hosted-test-token",
        f"Bearer {list('hosted-test-token')[::-1]!s}",
    ):
        response = hosted_client.get("/api/hosted/meta", headers={"Authorization": header})
        assert response.status_code == 401, header


def test_api_prefix_without_a_slash_is_guarded(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    assert hosted_client.get("/api").status_code == 401
    assert hosted_client.get("/api", headers=hosted_auth).status_code == 404


def test_token_is_checked_before_the_body(
    hosted_client: Any,
) -> None:
    response = hosted_client.post(
        "/api/hosted/check",
        content=b"x" * (MAX_BODY_BYTES + 1),
        headers={"content-type": "text/plain"},
    )
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"


def test_refusals_use_the_loopback_error_shape(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    refusals = [
        hosted_client.get("/api/hosted/meta"),
        hosted_client.post(
            "/api/hosted/check",
            content=b"{}",
            headers={**hosted_auth, "content-type": "text/plain"},
        ),
        hosted_client.post("/app.css", json={}),
        hosted_client.post(
            "/api/hosted/check",
            content=b"x" * (MAX_BODY_BYTES + 1),
            headers={**hosted_auth, "content-type": "application/json"},
        ),
    ]
    shapes = [
        (response.status_code, sorted(body), sorted(body.get("error", {})))
        for response in refusals
        for body in [response.json()]
    ]
    assert shapes == [
        (401, ["error"], ["code", "message"]),
        (415, ["error"], ["code", "message"]),
        (405, ["error"], ["code", "message"]),
        (413, ["error"], ["code", "message"]),
    ]
    messages = [
        str(body["error"]["message"])
        for _status, body in ((response.status_code, response.json()) for response in refusals)
    ]
    assert all(messages)
