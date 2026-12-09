"""The ``check`` route: parse, settings and roster issues without a workspace.

Marked RED for the wave that adds ``models.py`` and the compute routes.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests.friend.hosted.contract_cases import CONFIG_TEXT, SKIP_PATHS_TEXT

COMMENTED_TEXT = """\
# pipeline kept in the repository
trust:
  selfReview: "off"  # never approve its own pull request
  agentSandbox: dispatch

agents:
  reviewer:
    role: reviewer
    modelChain:
      - openai/gpt-5
"""


def _check(client: Any, auth: dict[str, str], text: str | None) -> Any:
    return client.post("/api/hosted/check", json={"configText": text}, headers=auth)


def test_null_text_is_an_empty_document(hosted_client: Any, hosted_auth: dict[str, str]) -> None:
    response = _check(hosted_client, hosted_auth, None)
    assert response.status_code == 200
    assert response.json() == {"issues": [], "document": {}}


def test_valid_commented_text_has_no_issue_and_keeps_its_document(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    import yaml

    response = _check(hosted_client, hosted_auth, COMMENTED_TEXT)
    assert response.status_code == 200
    body = response.json()
    assert body["issues"] == []
    assert body["document"] == yaml.safe_load(COMMENTED_TEXT)


@pytest.mark.parametrize(
    "text",
    [
        "review:\n  mode: advisory\nreview:\n  mode: advisory\n",
        "a: !!python/object:os.system []\n",
        "- just\n- a list\n",
        "[" * 70 + "]" * 70,
    ],
    ids=["duplicate-key", "tag", "not-a-mapping", "too-deep"],
)
def test_unreadable_text_is_one_document_error(
    hosted_client: Any, hosted_auth: dict[str, str], text: str
) -> None:
    response = _check(hosted_client, hosted_auth, text)
    assert response.status_code == 200
    body = response.json()
    assert body["document"] is None
    assert len(body["issues"]) == 1
    issue = body["issues"][0]
    assert issue["severity"] == "error"
    assert issue["code"] == "document"
    assert issue["path"] == ""


def test_text_over_512_kib_is_refused_as_too_large(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    text = "a: " + "x" * (512 * 1024 + 1)
    response = _check(hosted_client, hosted_auth, text)
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "config-too-large"


def test_issues_equal_the_loopback_check_without_a_workflow(
    hosted_client: Any, hosted_auth: dict[str, str], tmp_path: Path
) -> None:
    from mergecraft.config.io import load_config_dict
    from mergecraft.friend.document import check
    from mergecraft.friend.workspaces import Workspace

    text = CONFIG_TEXT + "review:\n  bogusKey: true\n"
    workspace = Workspace(id="w", kind="local", root=tmp_path, repo=None, label="w", writable=False)
    workspace.config_path.parent.mkdir(parents=True)
    workspace.config_path.write_text(text, encoding="utf-8")
    expected = check(workspace, load_config_dict(workspace.config_path))

    response = _check(hosted_client, hosted_auth, text)
    assert response.status_code == 200
    assert response.json()["issues"] == expected


def test_valid_skip_paths_are_kept_and_raise_no_issue(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    response = _check(hosted_client, hosted_auth, SKIP_PATHS_TEXT)
    assert response.status_code == 200
    body = response.json()
    assert body["issues"] == []
    assert body["document"]["review"]["skipWhenOnly"] == ["docs/**"]


@pytest.mark.parametrize(
    "skip",
    [
        "review:\n  skipWhenOnly: docs/**\n",
        "review:\n  skipWhenOnly:\n" + "".join(f"    - path{i}\n" for i in range(65)),
        "review:\n  skipWhenOnly:\n    - " + "x" * 201 + "\n",
        "review:\n  skipWhenOnly:\n    - 1\n",
    ],
    ids=["not-a-list", "too-many", "too-long", "not-strings"],
)
def test_invalid_skip_paths_are_one_skip_paths_issue(
    hosted_client: Any, hosted_auth: dict[str, str], skip: str
) -> None:
    text = CONFIG_TEXT + skip
    response = _check(hosted_client, hosted_auth, text)
    assert response.status_code == 200
    issues = response.json()["issues"]
    skip_issues = [item for item in issues if item["code"] == "skip-paths"]
    assert len(skip_issues) == 1
    assert skip_issues[0]["severity"] == "error"
    assert skip_issues[0]["path"] == "review.skipWhenOnly"
    assert not [item for item in issues if item["code"] == "settings"]


def test_a_recursive_alias_is_one_document_error(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    response = _check(hosted_client, hosted_auth, "agents: &a\n  - *a\n")
    assert response.status_code == 200
    body = response.json()
    assert body["document"] is None
    assert len(body["issues"]) == 1
    assert body["issues"][0]["code"] == "document"
    assert len(response.content) < 10_000


def test_an_anchored_document_that_would_expand_hugely_is_refused(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    text = (
        "a: &a [1, 1, 1, 1, 1, 1, 1, 1, 1, 1]\n"
        "b: &b [" + ", ".join(["*a"] * 10) + "]\n"
        "c: &c [" + ", ".join(["*b"] * 10) + "]\n"
        "d: &d [" + ", ".join(["*c"] * 10) + "]\n"
        "e: &e [" + ", ".join(["*d"] * 10) + "]\n"
        "f: [" + ", ".join(["*e"] * 10) + "]\n"
    )
    assert len(text) < 2_000
    response = _check(hosted_client, hosted_auth, text)
    assert response.status_code == 200
    body = response.json()
    assert body["document"] is None
    assert len(body["issues"]) == 1
    assert "large" in body["issues"][0]["message"]
    assert len(response.content) < 10_000


def test_a_comment_inside_a_skipped_review_block_is_not_reported_removed(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    text = (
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
    response = _check(hosted_client, hosted_auth, text)
    assert response.status_code == 200
    body = response.json()
    assert [item for item in body["issues"] if item["code"] == "comments-removed"] == []
    assert body["document"]["review"]["skipWhenOnly"] == ["docs/**"]


def test_a_shared_long_scalar_cannot_be_multiplied_into_a_huge_answer(
    hosted_client: Any, hosted_auth: dict[str, str]
) -> None:
    text = 'a: &a "' + "x" * 60_000 + '"\nb: [' + ", ".join(["*a"] * 200) + "]\n"
    response = _check(hosted_client, hosted_auth, text)
    assert response.status_code == 200
    body = response.json()
    assert body["document"] is None
    assert len(body["issues"]) == 1
    assert "large" in body["issues"][0]["message"]
    assert len(response.content) < 10_000
