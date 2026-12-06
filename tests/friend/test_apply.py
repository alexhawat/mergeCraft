"""Applying a pipeline replaces only the roster keys (D5, spec §10.2)."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import yaml

PIPELINE_KEY_SET = {
    "agents",
    "models",
    "modelFallbacks",
    "allowFallback",
    "modelPin",
    "review",
    "providers",
}

TARGET: dict[str, Any] = {
    "push": "restricted",
    "shell": "restricted",
    "trust": {"selfReview": "off", "agentSandbox": "dispatch"},
    "runBounds": {"maxSeconds": 900},
    "agents": {
        "reviewer": {"role": "reviewer", "modelChain": ["anthropic/claude-sonnet"]},
        "verifier": {"role": "verifier", "modelChain": ["anthropic/claude-sonnet"]},
    },
    "models": ["anthropic/claude-sonnet"],
    "review": {"rosterRequired": "all", "fastPath": True},
    "providers": [
        {"label": "anthropic", "harness": "opencode", "envIndex": 1, "region": "us-east-1"}
    ],
}

PIPELINE: dict[str, Any] = {
    "agents": {
        "reviewer": {"role": "reviewer", "modelChain": ["anthropic/claude-opus"]},
        "reviewer2": {
            "role": "reviewer",
            "after": "reviewer",
            "modelChain": ["anthropic/claude-opus"],
        },
        "verifier": {"role": "verifier", "modelChain": ["anthropic/claude-opus"]},
    },
    "models": ["anthropic/claude-opus"],
    "allowFallback": False,
    "review": {"rosterRequired": "marked"},
    "providers": [{"label": "anthropic", "harness": "opencode"}],
}


def test_only_the_roster_keys_differ_between_input_and_output() -> None:
    from mergecraft.friend.library import apply

    before = copy.deepcopy(TARGET)
    result = apply(TARGET, PIPELINE)
    assert before == TARGET
    kept = {key: result[key] for key in TARGET if key not in PIPELINE_KEY_SET}
    expected = {key: TARGET[key] for key in TARGET if key not in PIPELINE_KEY_SET}
    assert kept == expected
    assert result["agents"] == PIPELINE["agents"]
    assert result["models"] == PIPELINE["models"]
    assert result["allowFallback"] is False
    assert result["review"]["rosterRequired"] == "marked"
    assert result["review"]["fastPath"] is True


def test_a_key_the_pipeline_lacks_is_removed() -> None:
    from mergecraft.friend.library import apply

    pipeline = {key: value for key, value in PIPELINE.items() if key != "allowFallback"}
    result = apply(TARGET, pipeline)
    assert "allowFallback" not in result


def test_comments_outside_the_roster_keys_survive_a_save(tmp_path: Path) -> None:
    from mergecraft.config.io import save_config_dict
    from mergecraft.friend.library import apply

    path = tmp_path / "config.yaml"
    path.write_text(
        "# keep this header\n"
        "trust:\n"
        "  selfReview: 'off'\n"
        "  agentSandbox: dispatch\n"
        "# keep this push comment\n"
        "push: restricted\n"
        "agents:\n"
        "  reviewer:\n"
        "    role: reviewer\n"
        "    modelChain:\n"
        "      - anthropic/claude-sonnet\n"
        "review:\n"
        "  rosterRequired: all\n"
        "  fastPath: true\n",
        encoding="utf-8",
    )
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    save_config_dict(path, apply(document, PIPELINE))
    text = path.read_text(encoding="utf-8")
    assert "# keep this header" in text
    assert "# keep this push comment" in text
    assert "push: restricted" in text
    assert "trust:" in text


def test_existing_provider_rows_keep_their_env_index_and_fields() -> None:
    from mergecraft.friend.library import apply

    target = copy.deepcopy(TARGET)
    pipeline = copy.deepcopy(PIPELINE)
    pipeline["providers"] = [{"label": "anthropic", "harness": "opencode"}]
    rows_before = copy.deepcopy(target["providers"])
    result = apply(target, pipeline)
    assert result["providers"] == rows_before


def test_a_missing_provider_is_reported_and_no_row_is_added() -> None:
    from mergecraft.friend.library import apply, missing_providers

    target = copy.deepcopy(TARGET)
    pipeline = copy.deepcopy(PIPELINE)
    pipeline["providers"] = [{"label": "openai", "harness": "opencode"}]
    rows_before = copy.deepcopy(target["providers"])
    result = apply(target, pipeline)
    assert result["providers"] == rows_before
    assert missing_providers(target, pipeline) == ["openai"]


def test_applying_the_same_pipeline_twice_is_a_no_op() -> None:
    from mergecraft.friend.library import apply

    once = apply(TARGET, PIPELINE)
    assert apply(once, PIPELINE) == once


def test_the_apply_route_returns_the_document_view_and_issues_and_writes_nothing(
    client: Any, workspace: Any, auth: dict[str, str]
) -> None:
    before = workspace.config_path.read_text(encoding="utf-8")
    response = client.post(
        f"/api/workspaces/{workspace.id}/apply",
        headers=auth,
        json={"source": {"template": "two-reviewers"}},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {"document", "view", "issues"}
    assert body["view"]["agents"]
    assert isinstance(body["issues"], list)
    assert workspace.config_path.read_text(encoding="utf-8") == before


def test_apply_preserves_an_unsaved_non_roster_edit(
    client: Any, workspace: Any, auth: dict[str, str]
) -> None:
    data = client.get(f"/api/workspaces/{workspace.id}/pipeline", headers=auth).json()
    document = data["document"]
    document["push"] = "unrestricted"
    response = client.post(
        f"/api/workspaces/{workspace.id}/apply",
        headers=auth,
        json={"source": {"template": "two-reviewers"}, "document": document},
    )
    assert response.status_code == 200, response.text
    applied = response.json()["document"]
    assert applied["push"] == "unrestricted"
    assert applied["agents"]["reviewer2"]


def test_the_apply_route_reports_a_missing_provider_with_the_command(
    client: Any, workspace: Any, auth: dict[str, str], library_dir: Path
) -> None:
    from mergecraft.friend.library import save

    pipeline = copy.deepcopy(PIPELINE)
    pipeline["providers"] = [{"label": "openai", "harness": "opencode"}]
    save("needs-openai", pipeline, directory=library_dir)
    response = client.post(
        f"/api/workspaces/{workspace.id}/apply",
        headers=auth,
        json={"source": {"library": "needs-openai"}},
    )
    assert response.status_code == 200, response.text
    messages = " ".join(item["message"] for item in response.json()["issues"])
    assert "mergecraft provider add --label openai" in messages
