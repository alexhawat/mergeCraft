"""The hosted app: its route table, ``meta``, the guard and the framing origin.

Marked RED for the wave that builds the app, its guard and ``meta``.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from mergecraft.friend.guard import MAX_BODY_BYTES
from tests.friend.hosted.conftest import FRAME_ANCESTOR
from tests.support.app_routes import route_table


def test_hosted_route_table(hosted_client: Any, hosted_settings: Any) -> None:
    from mergecraft.friend.hosted.server import create_hosted_app

    application = create_hosted_app(hosted_settings())
    table = route_table(application)
    paths = {path for _methods, path in table}
    assert "/host-origin.js" in paths
    assert any(path == "/api/hosted/meta" for path in paths)
    assert (["<mount>"], "") in table
    # ``meta`` and the generated module are the only GET routes; the compute
    # routes arrive with the waves that add them (the complete table is pinned
    # in ``test_compute_stages.py``).
    get_paths = sorted(path for methods, path in table if methods == ["GET"])
    assert get_paths == ["/api/hosted/meta", "/host-origin.js"]
    unexpected = [
        path
        for methods, path in table
        if path not in {"/api/hosted/meta", "/host-origin.js", ""}
        and (methods != ["POST"] or not path.startswith("/api/hosted/"))
    ]
    assert unexpected == []


def test_hosted_app_has_no_laptop_route(hosted_settings: Any) -> None:
    from mergecraft.friend.hosted.server import create_hosted_app

    recorded = route_table(create_hosted_app(hosted_settings()))
    paths = [path for _methods, path in recorded]
    for forbidden in (
        "/api/session",
        "/api/workspaces",
        "/api/repos",
        "/api/library",
        "/api/runs",
        "/api/templates",
    ):
        assert not any(path == forbidden or path.startswith(f"{forbidden}/") for path in paths)


def test_meta_answers_contract_version_and_features(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    import mergecraft
    from mergecraft.friend.hosted import CONTRACT_VERSION

    response = hosted_client.get("/api/hosted/meta", headers=hosted_auth)
    assert response.status_code == 200
    body = response.json()
    assert body["contract"] == CONTRACT_VERSION
    assert body["version"] == mergecraft.__version__
    assert {"check", "edit", "view", "route", "stages"} <= set(body["features"])
    assert len(body["features"]) == len(set(body["features"]))


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_the_contract_version_is_two(hosted_client: Any, hosted_auth: dict[str, str]) -> None:
    """The editor speaks contract 2 and nothing answers under contract 1."""
    from mergecraft.friend.hosted import CONTRACT_VERSION

    body = hosted_client.get("/api/hosted/meta", headers=hosted_auth).json()
    assert CONTRACT_VERSION == 2
    assert body["contract"] == 2


@pytest.mark.xfail(reason="green after W3", strict=True)
def test_meta_features_include_plan_and_catalog(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    response = hosted_client.get("/api/hosted/meta", headers=hosted_auth)
    features = response.json()["features"]
    assert features == ["check", "edit", "view", "route", "stages", "plan", "catalog"]


def test_api_without_token_is_401(hosted_client: Any) -> None:
    meta = hosted_client.get("/api/hosted/meta")
    assert meta.status_code == 401
    assert meta.json() == {"error": {"code": "unauthorized", "message": "unauthorized"}}
    post = hosted_client.post("/api/hosted/check", json={"configText": None})
    assert post.status_code == 401
    assert post.json()["error"]["code"] == "unauthorized"


def test_api_with_wrong_token_is_401(hosted_client: Any) -> None:
    wrong = {"Authorization": "Bearer hosted-test-tokeX"}
    assert hosted_client.get("/api/hosted/meta", headers=wrong).status_code == 401
    assert (
        hosted_client.get(
            "/api/hosted/meta", headers={"Authorization": "hosted-test-token"}
        ).status_code
        == 401
    )


def test_unknown_api_path_is_401_without_and_404_with_the_token(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    assert hosted_client.get("/api/hosted/nope").status_code == 401
    assert hosted_client.get("/api/hosted/nope", headers=hosted_auth).status_code == 404


def test_body_must_be_json_415(hosted_client: Any, hosted_auth: dict[str, str]) -> None:
    response = hosted_client.post(
        "/api/hosted/check",
        content=b"{}",
        headers={**hosted_auth, "content-type": "text/plain"},
    )
    assert response.status_code == 415
    assert response.json()["error"]["code"] == "unsupported-media-type"


def test_body_over_one_mebibyte_is_413(hosted_client: Any, hosted_auth: dict[str, str]) -> None:
    declared = hosted_client.post(
        "/api/hosted/check",
        content=b"x" * (MAX_BODY_BYTES + 1),
        headers={**hosted_auth, "content-type": "application/json"},
    )
    assert declared.status_code == 413
    assert declared.json()["error"]["code"] == "body-too-large"

    def chunks() -> Any:
        remaining = MAX_BODY_BYTES + 1
        while remaining > 0:
            piece = b"x" * min(65536, remaining)
            remaining -= len(piece)
            yield piece

    chunked = hosted_client.post(
        "/api/hosted/check",
        content=chunks(),
        headers={**hosted_auth, "content-type": "application/json"},
    )
    assert chunked.status_code == 413
    assert chunked.json()["error"]["code"] == "body-too-large"


def test_static_get_needs_no_token(hosted_client: Any) -> None:
    response = hosted_client.get("/app.css")
    assert response.status_code == 200


def test_static_post_is_405(hosted_client: Any) -> None:
    response = hosted_client.post("/app.css", json={})
    assert response.status_code == 405
    assert response.json()["error"]["code"] == "method-not-allowed"


def test_every_response_carries_the_three_headers(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    responses = [
        hosted_client.get("/api/hosted/meta", headers=hosted_auth),
        hosted_client.get("/api/hosted/meta"),
        hosted_client.get("/api/hosted/nope", headers=hosted_auth),
        hosted_client.post(
            "/api/hosted/check",
            content=b"{}",
            headers={**hosted_auth, "content-type": "text/plain"},
        ),
        hosted_client.post("/app.css", json={}),
        hosted_client.get("/app.css"),
        hosted_client.get("/no-such-file.css"),
    ]
    expected = {
        "x-content-type-options": "nosniff",
        "cache-control": "no-store",
        "content-security-policy": (
            f"default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
            f"connect-src 'none'; frame-ancestors {FRAME_ANCESTOR}; base-uri 'none'; "
            f"form-action 'none'"
        ),
    }
    wrong = [
        (response.status_code, name, response.headers.get(name))
        for response in responses
        for name, value in expected.items()
        if response.headers.get(name) != value
    ]
    assert wrong == []


def test_policy_names_exactly_the_one_origin(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    policy = hosted_client.get("/api/hosted/meta", headers=hosted_auth).headers[
        "content-security-policy"
    ]
    assert policy.count(FRAME_ANCESTOR) == 1
    assert "frame-ancestors" in policy


def test_static_has_allow_origin_star_and_no_other_cors_header(
    hosted_client: Any,
) -> None:
    response = hosted_client.get("/app.css")
    assert response.headers["access-control-allow-origin"] == "*"
    cors = [name for name in response.headers if name.lower().startswith("access-control-")]
    assert cors == ["access-control-allow-origin"]


def test_api_has_no_cors_header(hosted_client: Any, hosted_auth: dict[str, str]) -> None:
    response = hosted_client.get("/api/hosted/meta", headers=hosted_auth)
    assert not [name for name in response.headers if name.lower().startswith("access-control-")]


def test_no_host_or_origin_check(hosted_client: Any, hosted_auth: dict[str, str]) -> None:
    response = hosted_client.get(
        "/api/hosted/meta",
        headers={
            **hosted_auth,
            "Host": "elsewhere.example",
            "Origin": "https://elsewhere.example",
        },
    )
    assert response.status_code == 200


def test_host_origin_module_is_the_json_encoded_origin(hosted_client: Any) -> None:
    response = hosted_client.get("/host-origin.js")
    assert response.status_code == 200
    assert response.text == f'export const HOST_ORIGIN = "{FRAME_ANCESTOR}";\n'
    assert response.headers["content-type"].startswith("text/javascript")


def test_no_static_file_is_named_host_origin_js(hosted_client: Any) -> None:
    from mergecraft.friend.server import static_directory

    # The module is generated by the app's route, never shipped as a file.
    assert hosted_client.get("/host-origin.js").status_code == 200
    assert not (static_directory() / "host-origin.js").exists()


def test_contract_json_equals_the_constant() -> None:
    from mergecraft.friend.hosted import CONTRACT_VERSION
    from tests.friend.hosted.contract_cases import CONTRACT_DIR, document_bytes

    assert (CONTRACT_DIR / "contract.json").read_bytes() == document_bytes(
        {"contract": CONTRACT_VERSION}
    )


def test_my_ci_copy_is_my_ci_s_own_and_speaks_the_same_contract() -> None:
    from mergecraft.friend.hosted import CONTRACT_VERSION
    from tests.friend.hosted.contract_cases import CONTRACT_DIR

    expected = {
        "effective.json",
        "effective-v2.json",
        "index.json",
        "key-audit.json",
        "load-v2.json",
        "pipeline-v2.json",
        "preview.json",
        "repo.json",
        "repos.json",
        "review.json",
    }
    documents = sorted((CONTRACT_DIR / "my-ci").glob("*.json"))
    assert {path.name for path in documents} == expected
    parsed = {path.name: json.loads(path.read_text(encoding="utf-8")) for path in documents}
    provisional = [name for name, body in parsed.items() if "provisional" in body]
    assert provisional == []
    assert parsed["index.json"]["contract"] == CONTRACT_VERSION
