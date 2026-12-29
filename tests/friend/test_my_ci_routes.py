"""The loopback my-ci routes, the mark, in-process compute and the save (D4-D9)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from tests.friend.support_my_ci import (
    FIXTURES,
    ORIGIN,
    TOKEN,
    Stub,
    answer,
    auth,
    connection,
    laptop_client,
    refusing_answer,
    state_with_my_ci,
)

VIEW_REQUEST = Path(__file__).resolve().parent / "hosted" / "contract" / "compute"
RECORDED_VIEW = VIEW_REQUEST / "view-two-my-ci-reviewers.request.json"
RECORDED_ANSWER = VIEW_REQUEST / "view-two-my-ci-reviewers.answer.json"


def _app(root: Path, stub: Stub, **kwargs: Any) -> Any:
    return laptop_client(state_with_my_ci(root, connection(stub), **kwargs))


def _connection_with(handler: Any) -> Any:
    from mergecraft.friend.hosted.client import MyCiClient
    from mergecraft.friend.state import MyCiConnection

    return MyCiConnection(
        origin=ORIGIN,
        client=MyCiClient(ORIGIN, TOKEN, transport=httpx.MockTransport(handler)),
        contract=1,
        state="ok",
    )


def test_every_route_needs_the_session_token(friend_repo: Path) -> None:
    stub = Stub()
    client = _app(friend_repo, stub)
    calls = [
        ("get", "/api/my-ci", None),
        ("get", "/api/my-ci/repos", None),
        ("get", "/api/my-ci/repos/o/r", None),
        ("post", "/api/my-ci/repos/o/r/effective", {"baseText": None}),
        ("put", "/api/my-ci/repos/o/r/review", {"revision": "x"}),
        ("post", "/api/my-ci/compute/view", {}),
    ]
    responses = [
        (
            path,
            getattr(client, method)(path, json=body)
            if body is not None
            else getattr(client, method)(path),
        )
        for method, path, body in calls
    ]
    assert [
        (path, response.status_code) for path, response in responses if response.status_code != 401
    ] == []
    assert stub.calls == []


def test_my_ci_meta_reports_the_start_origin(friend_repo: Path) -> None:
    client = _app(friend_repo, Stub())
    response = client.get("/api/my-ci", headers=auth())
    assert response.status_code == 200
    body = response.json()
    assert body["origin"] == ORIGIN
    assert body["contract"] == 1
    assert body["state"] == "ok"
    assert body["writable"] is None
    assert body["reason"] is None
    assert body["tab"] == f"{ORIGIN}/?view=mergecraft"


def test_key_link_is_built_from_the_start_address(friend_repo: Path) -> None:
    body = _app(friend_repo, Stub()).get("/api/my-ci", headers=auth()).json()
    assert body["tab"].startswith(ORIGIN)
    assert body["tab"] == f"{ORIGIN}/?view=mergecraft"


def test_a_repository_my_ci_does_not_list_is_404_and_my_ci_is_not_called(
    friend_repo: Path,
) -> None:
    stub = Stub()
    client = _app(friend_repo, stub)
    response = client.get("/api/my-ci/repos/o/absent", headers=auth())
    assert response.status_code == 404
    assert not [path for path in stub.paths() if path.endswith("/repos/o/absent")]


def test_owner_and_name_must_match_the_pattern(friend_repo: Path) -> None:
    stub = Stub()
    client = _app(friend_repo, stub)
    response = client.get("/api/my-ci/repos/o/r%20x", headers=auth())
    assert response.status_code == 404
    assert stub.calls == []


def test_compute_runs_in_process(friend_repo: Path) -> None:
    stub = Stub()
    client = _app(friend_repo, stub)
    request = json.loads(RECORDED_VIEW.read_text(encoding="utf-8"))
    expected = json.loads(RECORDED_ANSWER.read_text(encoding="utf-8"))
    response = client.post("/api/my-ci/compute/view", json=request["body"], headers=auth())
    assert response.status_code == 200, response.text
    assert response.json() == expected["body"]
    assert stub.calls == []


def test_an_unknown_compute_name_is_404(friend_repo: Path) -> None:
    client = _app(friend_repo, Stub())
    response = client.post("/api/my-ci/compute/nope", json={}, headers=auth())
    assert response.status_code == 404


def test_effective_is_relayed_with_the_draft(friend_repo: Path) -> None:
    stub = Stub()
    client = _app(friend_repo, stub)
    draft = answer("effective")["request"]["body"]
    response = client.post("/api/my-ci/repos/o/r/effective", json=draft, headers=auth())
    assert response.status_code == 200, response.text
    assert response.json() == answer("effective")["body"]
    relayed = [item for item in stub.requests if item["path"].endswith("/effective")]
    assert len(relayed) == 1
    assert relayed[0]["body"] == draft


def test_not_loaded_triggers_one_load_and_one_retry(friend_repo: Path) -> None:
    seen = {"effective": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/effective"):
            seen["effective"] += 1
            recorded = answer("effective", "not-loaded" if seen["effective"] == 1 else "success")
        elif request.url.path.endswith("/repos"):
            recorded = answer("repos", "success")
        else:
            recorded = answer("repo", "success")
        return httpx.Response(recorded["status"], json=recorded["body"])

    client = laptop_client(state_with_my_ci(friend_repo, _connection_with(handler)))
    draft = answer("effective")["request"]["body"]
    response = client.post("/api/my-ci/repos/o/r/effective", json=draft, headers=auth())
    assert response.status_code == 200, response.text
    assert seen["effective"] == 2


def test_save_sends_one_put_with_the_revision(friend_repo: Path) -> None:
    stub = Stub()
    client = _app(friend_repo, stub)
    body = answer("review")["request"]["body"]
    response = client.put("/api/my-ci/repos/o/r/review", json=body, headers=auth())
    assert response.status_code == 200, response.text
    puts = [item for item in stub.requests if item["method"] == "PUT"]
    assert len(puts) == 1
    assert puts[0]["body"] == body


def test_stale_is_409_with_the_current_revision(friend_repo: Path) -> None:
    client = _app(friend_repo, Stub({"review": "stale"}))
    body = answer("review")["request"]["body"]
    response = client.put("/api/my-ci/repos/o/r/review", json=body, headers=auth())
    assert response.status_code == 409
    payload = response.json()
    assert payload["error"]["code"] == "stale"
    assert payload["revision"] == answer("review", "stale")["body"]["revision"]


def test_read_only_and_invalid_pass_my_ci_s_code_and_sentence(friend_repo: Path) -> None:
    read_only = _app(friend_repo, Stub({"review": "read-only"}))
    body = answer("review")["request"]["body"]
    response = read_only.put("/api/my-ci/repos/o/r/review", json=body, headers=auth())
    assert response.status_code == 409
    assert response.json()["error"]["message"] == answer("review", "read-only")["body"]["detail"]

    def invalid(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/repos"):
            recorded = answer("repos", "success")
            return httpx.Response(recorded["status"], json=recorded["body"])
        return refusing_answer()

    invalid_app = laptop_client(state_with_my_ci(friend_repo, _connection_with(invalid)))
    response = invalid_app.put("/api/my-ci/repos/o/r/review", json=body, headers=auth())
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid"
    assert response.json()["error"]["message"] == "not valid"


def test_403_marks_the_connection_read_only_with_the_reason(friend_repo: Path) -> None:
    stub = Stub({"review": "forbidden"})
    state = state_with_my_ci(friend_repo, connection(stub))
    client = laptop_client(state)
    body = answer("review")["request"]["body"]
    response = client.put("/api/my-ci/repos/o/r/review", json=body, headers=auth())
    assert response.status_code == 403
    meta = client.get("/api/my-ci", headers=auth()).json()
    assert meta["writable"] is False
    assert "write-config" in meta["reason"]
    assert state.my_ci.writable is False


def _shape_two(*, lens: str | None = None, required: bool = True) -> list[dict[str, Any]]:
    """A contract 2 pipeline: sequential by default, a lens when asked."""
    slot = {"label": "Primary", "model": "openai/gpt-5", "credential": "OPENAI_API_KEY"}
    return [
        {
            "name": "reviewer",
            "label": "Primary",
            "after": None,
            "lens": None,
            "required": True,
            "timeoutSeconds": None,
            "chain": [dict(slot)],
        },
        {
            "name": "reviewer-2",
            "label": "Second",
            "after": "reviewer",
            "lens": lens,
            "required": required,
            "timeoutSeconds": None,
            "chain": [dict(slot, model="anthropic/claude-sonnet", credential="TEAM_B_API_KEY")],
        },
    ]


def test_a_save_to_a_contract_one_my_ci_sends_chains(friend_repo: Path) -> None:
    stub = Stub()
    client = _app(friend_repo, stub)
    body = {**answer("review")["request"]["body"], "pipeline": _shape_two()}
    response = client.put("/api/my-ci/repos/o/r/review", json=body, headers=auth())
    assert response.status_code == 200, response.text
    sent = [item for item in stub.requests if item["method"] == "PUT"][-1]["body"]
    assert sent["pipeline"] == [
        [{"label": "Primary", "model": "openai/gpt-5", "credential": "OPENAI_API_KEY"}],
        [
            {
                "label": "Primary",
                "model": "anthropic/claude-sonnet",
                "credential": "TEAM_B_API_KEY",
            }
        ],
    ]
    assert sent["settings"] == body["settings"]
    assert sent["revision"] == body["revision"]


@pytest.mark.parametrize(
    ("field", "value", "reason"),
    [
        ("lens", "security", "carries a lens"),
        ("timeoutSeconds", 90, "carries a timeout"),
        ("required", False, "is not required"),
        ("after", None, "does not run after the reviewer before it"),
    ],
)
def test_a_save_to_a_contract_one_my_ci_refuses_what_it_cannot_express(
    friend_repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    field: str,
    value: str | int | None,
    reason: str,
) -> None:
    from mergecraft.friend.hosted.models import ContractOneError

    # Internal diagnostics must never become part of the HTTP response.
    monkeypatch.setattr(ContractOneError, "__str__", lambda self: "private diagnostic")
    stub = Stub()
    client = _app(friend_repo, stub)
    pipeline = _shape_two()
    pipeline[1][field] = value
    body = {**answer("review")["request"]["body"], "pipeline": pipeline}
    response = client.put("/api/my-ci/repos/o/r/review", json=body, headers=auth())
    assert response.status_code == 409, response.text
    assert response.json()["error"] == {
        "code": "contract",
        "message": f"my-ci speaks contract 1 and this pipeline cannot be written there: reviewer-2 {reason}",
    }
    assert not [item for item in stub.requests if item["method"] == "PUT"]


def test_a_save_to_a_contract_two_my_ci_sends_the_reviewers(friend_repo: Path) -> None:
    stub = Stub()
    connection_two = connection(stub, contract=2)
    client = laptop_client(state_with_my_ci(friend_repo, connection_two))
    pipeline = _shape_two(lens="security")
    body = {**answer("review")["request"]["body"], "pipeline": pipeline}
    response = client.put("/api/my-ci/repos/o/r/review", json=body, headers=auth())
    assert response.status_code == 200, response.text
    sent = [item for item in stub.requests if item["method"] == "PUT"][-1]["body"]
    assert sent["pipeline"] == pipeline


def test_an_effective_draft_to_a_contract_one_my_ci_carries_chains(friend_repo: Path) -> None:
    stub = Stub()
    client = _app(friend_repo, stub)
    draft = {**answer("effective")["request"]["body"], "pipeline": _shape_two()}
    response = client.post("/api/my-ci/repos/o/r/effective", json=draft, headers=auth())
    assert response.status_code == 200, response.text
    sent = [item for item in stub.requests if item["path"].endswith("/effective")][-1]["body"]
    assert sent["pipeline"] == [
        [{"label": "Primary", "model": "openai/gpt-5", "credential": "OPENAI_API_KEY"}],
        [
            {
                "label": "Primary",
                "model": "anthropic/claude-sonnet",
                "credential": "TEAM_B_API_KEY",
            }
        ],
    ]


def test_a_save_without_a_pipeline_sends_an_empty_one(friend_repo: Path) -> None:
    for contract in (1, 2):
        stub = Stub()
        connection_n = connection(stub, contract=contract)
        client = laptop_client(state_with_my_ci(friend_repo, connection_n))
        response = client.put("/api/my-ci/repos/o/r/review", json={"revision": "x"}, headers=auth())
        assert response.status_code == 200, (contract, response.text)
        sent = [item for item in stub.requests if item["method"] == "PUT"][-1]["body"]
        assert sent["pipeline"] == [], contract


def test_a_malformed_pipeline_to_a_contract_one_my_ci_is_422(friend_repo: Path) -> None:
    stub = Stub()
    client = _app(friend_repo, stub)
    body = {
        **answer("review")["request"]["body"],
        "pipeline": [
            [{"label": "Primary", "model": "not a model", "credential": "OPENAI_API_KEY"}]
        ],
    }
    response = client.put("/api/my-ci/repos/o/r/review", json=body, headers=auth())
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "invalid"
    assert not [item for item in stub.requests if item["method"] == "PUT"]


def test_a_structurally_malformed_pipeline_is_422_not_500(friend_repo: Path) -> None:
    slot = {"label": "Primary", "model": "openai/gpt-5", "credential": "OPENAI_API_KEY"}
    for pipeline in ([[]], [None], [5], [[slot] for _ in range(17)]):
        stub = Stub()
        client = _app(friend_repo, stub)
        body = {**answer("review")["request"]["body"], "pipeline": pipeline}
        response = client.put("/api/my-ci/repos/o/r/review", json=body, headers=auth())
        assert response.status_code == 422, (pipeline, response.text)
        assert response.json()["error"]["code"] == "invalid"
        assert not [item for item in stub.requests if item["method"] == "PUT"]


def test_no_write_is_sent_to_learn_the_scope(friend_repo: Path) -> None:
    stub = Stub()
    client = _app(friend_repo, stub)
    meta = client.get("/api/my-ci", headers=auth()).json()
    assert meta["writable"] is None
    assert not [item for item in stub.requests if item["method"] == "PUT"]


def test_marked_rows_carry_my_ci_and_unreviewed_ones_do_not(friend_repo: Path, github: Any) -> None:
    github.add_repo("o/r")
    github.add_repo("o/other")
    client = _app(friend_repo, Stub(), github=github)
    rows = client.get("/api/repos", headers=auth()).json()["repos"]
    by_name = {row["repo"].lower(): row for row in rows}
    assert by_name["o/r"]["myCi"] == {
        "mode": "run",
        "review": True,
        "reviewers": "base",
        "blockers": [],
    }
    assert "myCi" not in by_name["o/other"]


def test_matching_ignores_case(friend_repo: Path, github: Any) -> None:
    github.add_repo("O/R")
    client = _app(friend_repo, Stub(), github=github)
    rows = client.get("/api/repos", headers=auth()).json()["repos"]
    assert rows[0]["myCi"]["mode"] == "run"


def test_a_local_workspace_is_marked_in_the_session(friend_repo: Path) -> None:
    from mergecraft.friend.workspaces import Workspace

    workspace = Workspace(
        id="local",
        kind="local",
        root=friend_repo,
        repo="o/r",
        label="repo",
        writable=True,
    )
    client = _app(friend_repo, Stub(), workspaces=(workspace,))
    body = client.get("/api/session", headers=auth()).json()
    assert body["workspaces"][0]["myCi"]["review"] is True


def test_contract_mismatch_marks_nothing_and_reports_the_reason(
    friend_repo: Path, github: Any
) -> None:
    github.add_repo("o/r")
    state = state_with_my_ci(
        friend_repo,
        connection(state="contract-mismatch", contract=2, detail="my-ci speaks contract 2"),
        github=github,
    )
    client = laptop_client(state)
    meta = client.get("/api/my-ci", headers=auth()).json()
    assert meta["state"] == "contract-mismatch"
    assert meta["reason"] == "my-ci speaks contract 2"
    rows = client.get("/api/repos", headers=auth()).json()["repos"]
    assert rows
    assert all("myCi" not in row for row in rows)


def test_add_on_off_404_marks_nothing(friend_repo: Path, github: Any) -> None:
    github.add_repo("o/r")
    state = state_with_my_ci(
        friend_repo,
        connection(state="not-found", detail="my-ci's mergeCraft add-on is off"),
        github=github,
    )
    client = laptop_client(state)
    meta = client.get("/api/my-ci", headers=auth()).json()
    assert meta["state"] == "not-found"
    checked_rows = list(client.get("/api/repos", headers=auth()).json()["repos"])
    assert checked_rows
    assert all("myCi" not in row for row in checked_rows)


def test_unreachable_my_ci_leaves_the_editor_working(friend_repo: Path, github: Any) -> None:
    github.add_repo("o/r")
    state = state_with_my_ci(
        friend_repo,
        connection(state="unreachable", contract=None, detail="my-ci did not answer"),
        github=github,
    )
    client = laptop_client(state)
    assert client.get("/api/session", headers=auth()).status_code == 200
    assert client.get("/api/repos", headers=auth()).status_code == 200
    assert client.get("/api/my-ci", headers=auth()).json()["state"] == "unreachable"


def test_no_answer_has_a_field_for_a_secret_value(friend_repo: Path) -> None:
    stub = Stub()
    client = _app(friend_repo, stub)
    draft = answer("effective")["request"]["body"]
    bodies = [
        client.get("/api/my-ci", headers=auth()).json(),
        client.get("/api/my-ci/repos", headers=auth()).json(),
        client.get("/api/my-ci/repos/o/r", headers=auth()).json(),
        client.post("/api/my-ci/repos/o/r/effective", json=draft, headers=auth()).json(),
        client.put(
            "/api/my-ci/repos/o/r/review", json=answer("review")["request"]["body"], headers=auth()
        ).json(),
    ]
    assert [body for body in bodies if TOKEN in json.dumps(body)] == []
    assert bodies[3]["secretNames"] == ["OPENAI_API_KEY"]


def test_the_route_error_bodies_match_the_transport_fixture(friend_repo: Path) -> None:
    """The bodies the page's transport sees are the route's real answers."""
    import json as _json

    fixture = _json.loads((FIXTURES / "route-errors.json").read_text(encoding="utf-8"))

    stale = _app(friend_repo, Stub({"review": "stale"}))
    response = stale.put(
        "/api/my-ci/repos/o/r/review",
        json=answer("review")["request"]["body"],
        headers=auth(),
    )
    assert response.status_code == fixture["stale"]["status"]
    assert response.json() == fixture["stale"]["body"]

    read_only = _app(friend_repo, Stub({"review": "read-only"}))
    response = read_only.put(
        "/api/my-ci/repos/o/r/review",
        json=answer("review")["request"]["body"],
        headers=auth(),
    )
    assert response.status_code == fixture["read-only"]["status"]
    assert response.json() == fixture["read-only"]["body"]

    def invalid(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/repos"):
            recorded = answer("repos", "success")
            return httpx.Response(recorded["status"], json=recorded["body"])
        return refusing_answer()

    broken = laptop_client(state_with_my_ci(friend_repo, _connection_with(invalid)))
    response = broken.put(
        "/api/my-ci/repos/o/r/review",
        json=answer("review")["request"]["body"],
        headers=auth(),
    )
    assert response.status_code == fixture["invalid"]["status"]
    assert response.json() == fixture["invalid"]["body"]


def test_a_stalled_my_ci_is_asked_once_per_page(friend_repo: Path, github: Any) -> None:
    """A my-ci that answered `meta` and then stalls costs one call, not one per row."""
    github.add_repo("o/r")
    github.add_repo("o/other")
    calls = {"repos": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/repos"):
            calls["repos"] += 1
            raise httpx.ConnectError("stalled", request=request)
        recorded = answer("repo", "success")
        return httpx.Response(recorded["status"], json=recorded["body"])

    client = laptop_client(state_with_my_ci(friend_repo, _connection_with(handler), github=github))
    response = client.get("/api/repos", headers=auth())
    assert response.status_code == 200
    assert calls["repos"] == 1
    checked_rows = list(response.json()["repos"])
    assert checked_rows
    assert all("myCi" not in row for row in checked_rows)

    response = client.get("/api/my-ci/repos/o/r", headers=auth())
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "unreachable"
