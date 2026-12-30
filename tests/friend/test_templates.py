"""The four starter templates (D6, spec §10.3)."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

IDS = ("single-reviewer", "primary-backup", "two-reviewers", "reviewer-security-lens")


def _workspace(tmp_path: Path, config: dict[str, Any] | None = None) -> Any:
    from mergecraft.friend.workspaces import local_workspace

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    if config is not None:
        path = repo / ".mergecraft" / "config.yaml"
        path.parent.mkdir(parents=True)
        path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    workspace = local_workspace(repo)
    assert workspace is not None
    return workspace


def _document(workspace: Any, resolved: dict[str, Any]) -> dict[str, Any]:
    from mergecraft.cli.init_cmd import config_template
    from mergecraft.config.yaml_unique import safe_load_unique
    from mergecraft.friend.library import apply

    base = safe_load_unique(config_template()) or {}
    return apply(base, resolved["pipeline"])


def test_four_templates_with_cards_exist() -> None:
    from mergecraft.friend.templates import list_templates

    cards = {card["id"]: card for card in list_templates()}
    assert set(cards) == set(IDS)
    checked_cards = list(cards.values())
    assert checked_cards
    assert all(
        card["title"] and card["summary"] and isinstance(card["shape"], list) and card["shape"]
        for card in checked_cards
    )


def test_every_template_pipeline_is_already_only_roster_keys() -> None:
    from importlib.resources import files

    from mergecraft.config.yaml_unique import safe_load_unique
    from mergecraft.friend.library import pipeline_keys

    resource = files("mergecraft.data").joinpath("friend/templates")
    names = sorted(path.name for path in resource.iterdir() if path.name.endswith(".yaml"))
    assert names == [f"{template}.yaml" for template in sorted(IDS)]
    loaded = {
        name: safe_load_unique(resource.joinpath(name).read_text(encoding="utf-8"))
        for name in names
    }
    violations = [
        name
        for name, data in loaded.items()
        if not set(data) >= {"id", "title", "summary", "shape", "pipeline"}
        or pipeline_keys(data["pipeline"]) != data["pipeline"]
    ]
    assert violations == []


@pytest.mark.parametrize("template_id", IDS)
def test_each_template_applied_to_init_passes_the_check(tmp_path: Path, template_id: str) -> None:
    from mergecraft.friend.document import check
    from mergecraft.friend.templates import resolve

    workspace = _workspace(tmp_path)
    resolved = resolve(template_id, workspace)
    document = _document(workspace, resolved)
    errors = [item for item in check(workspace, document) if item["severity"] == "error"]
    assert errors == []


def test_two_reviewers_run_at_the_same_dispatch_level(tmp_path: Path) -> None:
    from mergecraft.friend.document import view
    from mergecraft.friend.templates import resolve

    workspace = _workspace(tmp_path)
    document = _document(workspace, resolve("two-reviewers", workspace))
    agents = view(workspace, document)["agents"]
    reviewers = [
        agent
        for agent in agents
        if agent["role"] == "reviewer" and agent["lens"] is None and agent["after"] is None
    ]
    assert {agent["name"] for agent in reviewers} >= {"reviewer", "reviewer2"}
    assert len({agent["level"] for agent in reviewers}) == 1


def test_the_security_lens_runs_after_the_reviewer(tmp_path: Path) -> None:
    from mergecraft.friend.document import view
    from mergecraft.friend.templates import resolve

    workspace = _workspace(tmp_path)
    document = _document(workspace, resolve("reviewer-security-lens", workspace))
    agents = view(workspace, document)["agents"]
    lens_agents = [agent for agent in agents if agent["lens"] == "security"]
    assert len(lens_agents) == 1
    assert lens_agents[0]["after"] == "reviewer"
    assert lens_agents[0]["level"] == 1


def test_primary_and_backup_has_a_two_long_chain(tmp_path: Path) -> None:
    from mergecraft.friend.templates import resolve

    workspace = _workspace(tmp_path)
    pipeline = resolve("primary-backup", workspace)["pipeline"]
    chain = pipeline["agents"]["reviewer"]["modelChain"]
    assert len(chain) == 2
    assert chain[0] != chain[1]


def test_one_unknown_provider_with_one_model_drops_the_secondary(tmp_path: Path) -> None:
    from mergecraft.friend.templates import resolve

    workspace = _workspace(
        tmp_path,
        {
            "providers": [{"label": "acme", "harness": "opencode", "envIndex": 1}],
            "models": ["acme/only"],
        },
    )
    resolved = resolve("primary-backup", workspace)
    chain = resolved["pipeline"]["agents"]["reviewer"]["modelChain"]
    assert chain == ["acme/only"]
    assert resolved["notes"]


def test_a_custom_provider_uses_its_registered_models(tmp_path: Path) -> None:
    from mergecraft.friend.templates import resolve

    workspace = _workspace(
        tmp_path,
        {
            "providers": [{"label": "acme", "harness": "opencode", "envIndex": 1}],
            "models": ["acme/only", "acme/backup"],
        },
    )
    resolved = resolve("primary-backup", workspace)
    chain = resolved["pipeline"]["agents"]["reviewer"]["modelChain"]
    assert chain == ["acme/only", "acme/backup"]


def test_resolve_answers_are_unchanged_for_every_template(tmp_path: Path) -> None:
    """The four answers on a workspace with no config, compared with literals.

    ``resolve`` keeps answering exactly this once it delegates to the
    document-taking function hosted mode needs.
    """
    from mergecraft.friend.templates import resolve

    workspace = _workspace(tmp_path)
    expected = {
        "single-reviewer": {
            "title": "Single reviewer",
            "shape": ["reviewer", "verifier"],
            "agents": {
                "reviewer": {"role": "reviewer", "modelChain": ["anthropic/claude-sonnet"]},
                "verifier": {"role": "verifier", "modelChain": ["anthropic/claude-sonnet"]},
            },
            "models": ["anthropic/claude-sonnet"],
            "notes": [],
        },
        "primary-backup": {
            "title": "Primary and backup model",
            "shape": ["reviewer", "verifier"],
            "agents": {
                "reviewer": {
                    "role": "reviewer",
                    "modelChain": ["anthropic/claude-sonnet", "anthropic/claude-haiku"],
                },
                "verifier": {"role": "verifier", "modelChain": ["anthropic/claude-sonnet"]},
            },
            "models": ["anthropic/claude-sonnet", "anthropic/claude-haiku"],
            "notes": [],
        },
        "two-reviewers": {
            "title": "Two reviewers in parallel",
            "shape": ["reviewer", "reviewer", "verifier"],
            "agents": {
                "reviewer": {"role": "reviewer", "modelChain": ["anthropic/claude-sonnet"]},
                "reviewer2": {"role": "reviewer", "modelChain": ["anthropic/claude-sonnet"]},
                "verifier": {"role": "verifier", "modelChain": ["anthropic/claude-sonnet"]},
            },
            "models": ["anthropic/claude-sonnet"],
            "notes": [],
        },
        "reviewer-security-lens": {
            "title": "Reviewer and security lens",
            "shape": ["reviewer", "lens", "verifier"],
            "agents": {
                "reviewer": {"role": "reviewer", "modelChain": ["anthropic/claude-sonnet"]},
                "security": {
                    "role": "reviewer",
                    "lens": "security",
                    "after": "reviewer",
                    "modelChain": ["anthropic/claude-sonnet"],
                },
                "verifier": {"role": "verifier", "modelChain": ["anthropic/claude-sonnet"]},
            },
            "models": ["anthropic/claude-sonnet"],
            "notes": [],
        },
    }
    answers = {template_id: resolve(template_id, workspace) for template_id in IDS}
    assert {
        template_id: {
            "title": answer["title"],
            "shape": answer["shape"],
            "agents": answer["pipeline"]["agents"],
            "models": answer["pipeline"]["models"],
            "notes": answer["notes"],
        }
        for template_id, answer in answers.items()
    } == expected
