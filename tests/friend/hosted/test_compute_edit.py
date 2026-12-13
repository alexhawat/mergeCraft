"""The ``edit`` route: operations folded in order, through the config writer.

Marked RED for the wave that adds ``models.py``, ``check`` and ``edit``.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

EDIT_TEXT = """\
providers:
  - label: openai
    harness: opencode
    envIndex: 1
    models:
      - id: gpt-5
        modelIndex: 1
      - id: o4
        modelIndex: 2
      - id: o3
        modelIndex: 3
models:
  - openai/gpt-5
  - openai/o4
  - openai/o3
agents:
  reviewer:
    role: reviewer
    modelChain:
      - openai/gpt-5
      - openai/o4
  reviewer-2:
    role: reviewer
    after: reviewer
    modelChain:
      - openai/gpt-5
  verifier:
    role: verifier
    modelChain:
      - openai/gpt-5
"""

LAPTOP_OPERATIONS: list[dict[str, Any]] = [
    {"kind": "agent.create", "name": "security", "role": "reviewer", "after": "reviewer"},
    {"kind": "agent.delete", "name": "reviewer-2"},
    {"kind": "agent.rename", "name": "reviewer-2", "to": "secondary"},
    {"kind": "agent.set", "name": "reviewer", "field": "required", "value": True},
    {"kind": "chain.assign", "name": "reviewer", "slot": "p0", "slug": "openai/o3"},
    {"kind": "chain.add", "name": "reviewer", "slug": "openai/o3"},
    {"kind": "chain.remove", "name": "reviewer", "slot": "p1"},
    {"kind": "chain.move", "name": "reviewer", "from": "p0", "to": "p1"},
]

COMMENTED_TEXT = """\
# committed by hand; keep every note
trust:
  selfReview: "off"
  agentSandbox: dispatch

agents:
  reviewer:
    role: reviewer
    modelChain:
      - openai/gpt-5

review:
  # the round budget my-ci also stores
  maxReviewRounds: 2
"""


def _edit(client: Any, auth: dict[str, str], text: str | None, operations: list[Any]) -> Any:
    return client.post(
        "/api/hosted/edit",
        json={"configText": text, "operations": operations},
        headers=auth,
    )


def _loopback_after(tmp_path: Path, op: dict[str, Any]) -> str:
    """Return the ``after`` text the loopback editor writes for *op*."""
    from tests.friend.conftest import TOKEN, build_client, build_state

    repo = tmp_path / f"repo-{op['kind'].replace('.', '-')}"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    config = repo / ".mergecraft" / "config.yaml"
    config.parent.mkdir(parents=True)
    config.write_text(EDIT_TEXT, encoding="utf-8")
    state = build_state(repo)
    workspace = state.workspaces[0]
    client = build_client(state)
    try:
        headers = {"Authorization": f"Bearer {TOKEN}"}
        document = yaml.safe_load(EDIT_TEXT)
        edited = client.post(
            f"/api/workspaces/{workspace.id}/pipeline/edit",
            json={"document": document, "op": op},
            headers=headers,
        )
        assert edited.status_code == 200, edited.text
        preview = client.post(
            f"/api/workspaces/{workspace.id}/pipeline/preview",
            json={"document": edited.json()["document"]},
            headers=headers,
        )
        assert preview.status_code == 200, preview.text
        return str(preview.json()["files"][0]["after"])
    finally:
        client.close()


@pytest.mark.parametrize("op", LAPTOP_OPERATIONS, ids=[op["kind"] for op in LAPTOP_OPERATIONS])
def test_each_laptop_operation_gives_the_text_the_loopback_save_writes(
    hosted_client: Any, hosted_auth: dict[str, str], tmp_path: Path, op: dict[str, Any]
) -> None:
    response = _edit(hosted_client, hosted_auth, EDIT_TEXT, [op])
    assert response.status_code == 200, response.text
    assert response.json()["configText"] == _loopback_after(tmp_path, op)


def test_operations_are_applied_in_order(hosted_client: Any, hosted_auth: dict[str, str]) -> None:
    operations = [
        {"kind": "agent.set", "name": "reviewer", "field": "required", "value": True},
        {"kind": "agent.set", "name": "reviewer", "field": "required", "value": False},
    ]
    response = _edit(hosted_client, hosted_auth, EDIT_TEXT, operations)
    assert response.status_code == 200
    document = yaml.safe_load(response.json()["configText"])
    assert document["agents"]["reviewer"]["required"] is False


def test_stage_set_and_unset_prunes_empty_mappings(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    set_trust = _edit(
        hosted_client,
        hosted_auth,
        None,
        [{"kind": "stage.set", "path": "trust", "value": {"selfReview": "off"}}],
    )
    assert set_trust.status_code == 200, set_trust.text
    assert yaml.safe_load(set_trust.json()["configText"]) == {"trust": {"selfReview": "off"}}

    unset = _edit(
        hosted_client,
        hosted_auth,
        set_trust.json()["configText"],
        [{"kind": "stage.set", "path": "trust.selfReview", "unset": True}],
    )
    assert unset.status_code == 200, unset.text
    assert yaml.safe_load(unset.json()["configText"]) == {}


@pytest.mark.parametrize(
    "path",
    ["review.skipWhenOnly", "review", "notAStage", "review.unknownKey"],
)
def test_stage_set_outside_a_stage_key_is_400(
    hosted_client: Any, hosted_auth: dict[str, str], path: str
) -> None:
    response = _edit(
        hosted_client, hosted_auth, None, [{"kind": "stage.set", "path": path, "value": 1}]
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "bad-op"


def test_unknown_kind_is_400_bad_op(hosted_client: Any, hosted_auth: dict[str, str]) -> None:
    response = _edit(hosted_client, hosted_auth, None, [{"kind": "agent.frobnicate"}])
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "bad-op"


def test_skip_paths_set_writes_the_list_and_an_empty_list_removes_the_key(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    written = _edit(
        hosted_client, hosted_auth, None, [{"kind": "skipPaths.set", "value": ["docs/**"]}]
    )
    assert written.status_code == 200, written.text
    assert yaml.safe_load(written.json()["configText"]) == {"review": {"skipWhenOnly": ["docs/**"]}}

    removed = _edit(
        hosted_client,
        hosted_auth,
        written.json()["configText"],
        [{"kind": "skipPaths.set", "value": []}],
    )
    assert removed.status_code == 200, removed.text
    assert yaml.safe_load(removed.json()["configText"]) == {}


@pytest.mark.parametrize(
    "value",
    [[f"path{i}" for i in range(65)], ["x" * 201], "docs/**", [1, 2]],
)
def test_skip_paths_over_the_bounds_is_400(
    hosted_client: Any, hosted_auth: dict[str, str], value: Any
) -> None:
    response = _edit(hosted_client, hosted_auth, None, [{"kind": "skipPaths.set", "value": value}])
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "bad-op"


def test_an_edit_elsewhere_leaves_the_skip_paths_lines_byte_identical(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    # Only a commented file is patched block by block; a comment-free file is
    # re-dumped whole, so this text keeps a comment to exercise the preserved
    # path the comment-free writer does not have.
    text = (
        "# committed by hand\n"
        "agents:\n"
        "  reviewer:\n"
        "    role: reviewer\n"
        "    modelChain:\n"
        "      - openai/gpt-5\n"
        "review:\n"
        "  skipWhenOnly:\n"
        "    - docs/**\n"
    )
    response = _edit(
        hosted_client,
        hosted_auth,
        text,
        [{"kind": "agent.set", "name": "reviewer", "field": "required", "value": True}],
    )
    assert response.status_code == 200, response.text
    assert "  skipWhenOnly:\n    - docs/**\n" in response.json()["configText"]


def test_refused_operation_is_409_with_the_roster_message(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    response = _edit(
        hosted_client,
        hosted_auth,
        EDIT_TEXT,
        [{"kind": "agent.create", "name": "reviewer", "role": "reviewer"}],
    )
    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "op-refused"
    assert "already exists" in error["message"]


def test_trust_change_on_a_commented_text_is_409_with_the_writer_message(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    response = _edit(
        hosted_client,
        hosted_auth,
        COMMENTED_TEXT,
        [
            {
                "kind": "stage.set",
                "path": "trust",
                "value": {"selfReview": "on", "agentSandbox": "dispatch"},
            }
        ],
    )
    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "writer-refused"
    assert "trust" in error["message"]


def test_comments_outside_the_changed_key_are_kept(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    response = _edit(
        hosted_client,
        hosted_auth,
        COMMENTED_TEXT,
        [{"kind": "agent.set", "name": "reviewer", "field": "required", "value": True}],
    )
    assert response.status_code == 200, response.text
    text = response.json()["configText"]
    assert "# committed by hand; keep every note" in text
    assert "# the round budget my-ci also stores" in text


def test_comment_warnings_are_separate_from_issues(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    text = COMMENTED_TEXT
    response = _edit(
        hosted_client,
        hosted_auth,
        text,
        [{"kind": "stage.set", "path": "review.maxReviewRounds", "value": 3}],
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert [item["code"] for item in body["commentWarnings"]] == ["comments-removed"]
    assert not [item for item in body["issues"] if item["code"] == "comments-removed"]


def test_null_text_creates_the_file_text(hosted_client: Any, hosted_auth: dict[str, str]) -> None:
    response = _edit(
        hosted_client, hosted_auth, None, [{"kind": "skipPaths.set", "value": ["docs/**"]}]
    )
    assert response.status_code == 200, response.text
    assert response.json()["configText"] == ("review:\n  skipWhenOnly:\n  - docs/**\n")


def test_diff_labels(hosted_client: Any, hosted_auth: dict[str, str]) -> None:
    response = _edit(
        hosted_client,
        hosted_auth,
        EDIT_TEXT,
        [{"kind": "agent.set", "name": "reviewer", "field": "required", "value": True}],
    )
    assert response.status_code == 200
    diff = response.json()["diff"]
    assert "--- .mergecraft/config.yaml (before)" in diff
    assert "+++ .mergecraft/config.yaml (after)" in diff
    assert "required: true" in diff


def test_more_than_64_operations_is_422(hosted_client: Any, hosted_auth: dict[str, str]) -> None:
    operations = [
        {"kind": "agent.set", "name": "reviewer", "field": "required", "value": True}
    ] * 65
    response = _edit(hosted_client, hosted_auth, EDIT_TEXT, operations)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "bad-request"


def test_unreadable_text_is_422_document(hosted_client: Any, hosted_auth: dict[str, str]) -> None:
    response = _edit(
        hosted_client,
        hosted_auth,
        "- not\n- a mapping\n",
        [{"kind": "agent.set", "name": "reviewer", "field": "required", "value": True}],
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "document"


def test_a_recursive_alias_is_422_document(hosted_client: Any, hosted_auth: dict[str, str]) -> None:
    response = _edit(
        hosted_client,
        hosted_auth,
        "agents: &a\n  - *a\n",
        [{"kind": "agent.set", "name": "reviewer", "field": "required", "value": True}],
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "document"


def test_a_comment_inside_an_unchanged_skipped_review_block_is_not_a_warning(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    text = (
        "# keep every line outside the changed block\n"
        "agents:\n"
        "  reviewer:\n"
        "    role: reviewer\n"
        "    modelChain:\n"
        "      - openai/gpt-5\n"
        "review:\n"
        "  # my-ci keeps this note\n"
        "  skipWhenOnly:\n"
        "    - docs/**\n"
    )
    response = _edit(
        hosted_client,
        hosted_auth,
        text,
        [{"kind": "agent.set", "name": "reviewer", "field": "required", "value": True}],
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert [item["code"] for item in body["commentWarnings"]] == []
    assert "  # my-ci keeps this note" in body["configText"]


def test_a_comment_lost_in_another_block_is_still_reported_when_review_comes_first(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    # ``review`` is the first changed top-level block, so the check's aggregated
    # warning names it; the agents comment is really removed by the rewrite and
    # must still be reported.
    text = (
        "# keep this line\n"
        "review:\n"
        "  # my-ci keeps this note\n"
        "  skipWhenOnly:\n"
        "    - docs/**\n"
        "agents:\n"
        "  # the reviewer note\n"
        "  reviewer:\n"
        "    role: reviewer\n"
        "    modelChain:\n"
        "      - openai/gpt-5\n"
    )
    response = _edit(
        hosted_client,
        hosted_auth,
        text,
        [{"kind": "agent.set", "name": "reviewer", "field": "required", "value": True}],
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert [item["code"] for item in body["commentWarnings"]] == ["comments-removed"]
    assert "agents" in body["commentWarnings"][0]["message"]
    assert "  # my-ci keeps this note" in body["configText"]
