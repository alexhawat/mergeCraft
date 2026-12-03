"""The roster operation route: apply, view, issues and refusals (spec §5.3; D2)."""

from __future__ import annotations

from typing import Any

import pytest


def _document(workspace: Any) -> dict[str, Any]:
    from mergecraft.config.io import load_config_dict

    return load_config_dict(workspace.config_path)


def _url(workspace: Any) -> str:
    return f"/api/workspaces/{workspace.id}/pipeline/edit"


def _set_required(name: str, value: bool) -> dict[str, Any]:
    return {"kind": "agent.set", "name": name, "field": "required", "value": value}


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_edit_returns_document_view_and_issues(
    client: Any, auth: dict[str, str], workspace: Any
) -> None:
    response = client.post(
        _url(workspace),
        headers=auth,
        json={"document": _document(workspace), "op": _set_required("reviewer2", False)},
    )
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"document", "view", "issues"}
    assert body["document"]["agents"]["reviewer2"]["required"] is False
    assert body["view"]["agents"]
    assert body["view"]["layout"]["nodes"]
    assert isinstance(body["issues"], list)


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_refused_operation_is_422_op_refused_with_the_message(
    client: Any, auth: dict[str, str], workspace: Any
) -> None:
    op = {"kind": "agent.create", "name": "reviewer2", "role": "reviewer"}
    response = client.post(
        _url(workspace), headers=auth, json={"document": _document(workspace), "op": op}
    )
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "op-refused"
    assert "agent 'reviewer2' already exists" in error["message"]


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_unknown_operation_is_400_bad_op(client: Any, auth: dict[str, str], workspace: Any) -> None:
    response = client.post(
        _url(workspace),
        headers=auth,
        json={"document": _document(workspace), "op": {"kind": "agent.nope"}},
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "bad-op"


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_edits_never_write_the_file(client: Any, auth: dict[str, str], workspace: Any) -> None:
    before = workspace.config_path.read_bytes()
    document = _document(workspace)
    responses = [
        client.post(_url(workspace), headers=auth, json={"document": document, "op": op})
        for op in (
            _set_required("reviewer2", False),
            {"kind": "agent.create", "name": "reviewer2", "role": "reviewer"},
            {"kind": "agent.nope"},
        )
    ]
    assert [response.status_code for response in responses] == [200, 422, 400]
    assert workspace.config_path.read_bytes() == before


@pytest.mark.xfail(reason="green after W2", strict=True)
def test_edit_route_needs_the_session_token(
    client: Any, auth: dict[str, str], workspace: Any
) -> None:
    body = {"document": _document(workspace), "op": _set_required("reviewer2", False)}
    response = client.post(_url(workspace), json=body)
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"
    assert client.post(_url(workspace), headers=auth, json=body).status_code == 200
