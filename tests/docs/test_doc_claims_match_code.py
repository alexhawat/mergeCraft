"""Eight doc claims are checked against the code they describe (R69, D13-D15).

Each test reads the corrected statement from the document and ties it to the
constant, function, workflow or file the code uses. A text-only comparison
between two repository strings is deliberately not enough.
"""

from __future__ import annotations

import ast
import inspect
import json
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import yaml

from mergecraft.agents.verifier import WITHDRAWN_FINDINGS_HEADING
from mergecraft.classify.reapproval import APPROVAL_CHECK_NAME
from mergecraft.config.trust_policy import is_fork_pull_request
from tests.ci.workflow_support import REPO_ROOT

if TYPE_CHECKING:
    from _pytest.monkeypatch import MonkeyPatch

_README = REPO_ROOT / "README.md"
_REVIEW_DOCTRINE = REPO_ROOT / "docs" / "REVIEW-DOCTRINE.md"
_AUTHENTICATION = REPO_ROOT / "docs" / "authentication.md"
_LLMS = REPO_ROOT / "llms.txt"
_ACTION_YML = REPO_ROOT / "action.yml"
_TRACING = REPO_ROOT / "docs" / "TRACING.md"
_WORKFLOWS_DOC = REPO_ROOT / "docs" / "workflows.md"
_HARDENED_TEMPLATE = REPO_ROOT / "scripts" / "example_workflows" / "hardened.yml.tpl"
_MINIMAL_EXAMPLE = REPO_ROOT / "examples" / "workflows" / "mergecraft.yml"
_PACKAGE_JSON = REPO_ROOT / "docker" / "agent-clis" / "package.json"
_EXPECTATION = REPO_ROOT / ".github" / "rulesets.expected.json"
_DOCKERFILE = REPO_ROOT / "docker" / "Dockerfile"


def _text(path: Path) -> str:
    assert path.is_file(), f"missing {path.relative_to(REPO_ROOT)}"
    return path.read_text(encoding="utf-8")


def _paragraph(text: str, opening: str) -> str:
    start = text.find(opening)
    assert start != -1, f"paragraph {opening!r} is missing"
    end = text.find("\n\n", start)
    return text[start : end if end != -1 else len(text)]


@pytest.mark.xfail(reason="green after W5", strict=True)
def test_drop_durability_matches_learnings_source() -> None:
    text = _text(_REVIEW_DOCTRINE)
    paragraph = _paragraph(text, "**A `drop`")
    assert WITHDRAWN_FINDINGS_HEADING in paragraph
    assert "base branch" in paragraph.lower()
    assert "committed" in paragraph.lower()
    assert "base commit" in paragraph.lower()
    assert "workspace" in paragraph.lower() or "ephemeral" in paragraph.lower()

    from mergecraft.review_policy import base_inputs
    from mergecraft.utils import learnings

    assert "learnings.md" in base_inputs.OPERATOR_INPUT_FILES
    source = inspect.getsource(base_inputs.resolve_operator_inputs)
    assert "base_sha" in source
    assert "read_base_file" in source
    assert learnings.persist_is_ephemeral() is True
    assert "commit" in inspect.getsource(learnings.persist_learnings).lower() or (
        "delta" in inspect.getsource(learnings.build_learnings_review_delta).lower()
    )


@pytest.mark.xfail(reason="green after W5", strict=True)
def test_authentication_names_approval_check_run_as_merge_gate() -> None:
    paragraph = _paragraph(_text(_AUTHENTICATION), "This repository has no separate approval App.")
    lowered = " ".join(paragraph.lower().split())
    assert f"`{APPROVAL_CHECK_NAME}` check run" in paragraph
    assert "merge gate" in lowered
    assert not re.search(r"`mergecraft review`[^.]*merge gate", paragraph), paragraph
    assert "workflow job name" in lowered


@pytest.mark.xfail(reason="green after W5", strict=True)
def test_llms_txt_says_check_run_not_commit_status() -> None:
    text = _text(_LLMS)
    assert "commit status" not in text.lower()
    assert "mergecraft-approval check run" in text
    status_source = _text(REPO_ROOT / "src" / "mergecraft" / "utils" / "status_checks.py")
    assert "/check-runs" in status_source
    assert "/statuses" not in status_source
    tree = ast.parse(status_source)
    assert any(
        isinstance(node, ast.Constant) and node.value == "/check-runs" for node in ast.walk(tree)
    )


def test_readme_fork_note_matches_workflow_posture(monkeypatch: MonkeyPatch) -> None:
    text = _text(_README)
    note = _paragraph(text, "> **Fork pull requests get no secrets.**")
    lowered = " ".join(note.lower().split())
    assert "no review runs" in lowered
    assert "must not report a passing check" in lowered

    hardened = yaml.safe_load(_text(_HARDENED_TEMPLATE))
    review_job = hardened["jobs"]["review"]
    assert review_job["env"]["SKIPPED_REVIEW"] == "fail"
    assert "HAS_AUTH" in str(review_job["env"])
    minimal = yaml.safe_load(_text(_MINIMAL_EXAMPLE))
    steps = minimal["jobs"]["mergecraft"]["steps"]
    assert any(str(step.get("uses", "")).startswith("alexhawat/mergeCraft@") for step in steps)
    assert not any("HAS_AUTH" in str(step) for step in steps)

    fork_event: dict[str, Any] = {
        "pull_request": {
            "head": {"repo": {"full_name": "fork/repo"}},
            "base": {"repo": {"full_name": "owner/repo"}},
        }
    }
    assert is_fork_pull_request(fork_event) is True
    from mergecraft.action.inputs import (
        ForkCredentialInvariantError,
        validate_fork_credential_invariant,
    )

    with pytest.raises(ForkCredentialInvariantError, match="fork pull request"):
        validate_fork_credential_invariant(
            event=fork_event,
            env={"CLAUDE_CODE_OAUTH_TOKEN": "placeholder-token"},
        )
    assert (
        is_fork_pull_request(
            {
                "pull_request": {
                    "head": {"repo": {"full_name": "owner/repo"}},
                    "base": {"repo": {"full_name": "owner/repo"}},
                }
            }
        )
        is False
    )


@pytest.mark.xfail(reason="green after W5", strict=True)
def test_readme_features_fork_row_matches_fork_note() -> None:
    text = _text(_README)
    row = next((line for line in text.splitlines() if "Fork PRs" in line), "")
    assert row, "README features table has no fork row"
    lowered = row.lower()
    assert "no secrets" in lowered
    assert "no review" in lowered
    assert "passing check" in lowered or "fail" in lowered
    assert "read-only analyzers" not in lowered
    dispatch_source = _text(REPO_ROOT / "src" / "mergecraft" / "action" / "review_dispatch.py")
    assert "no runnable model slug in chain" in dispatch_source
    hardened = yaml.safe_load(_text(_HARDENED_TEMPLATE))
    assert hardened["jobs"]["review"]["env"]["SKIPPED_REVIEW"] == "fail"


@pytest.mark.xfail(reason="green after W5", strict=True)
def test_action_yml_descriptions_match_image_and_drop_issue_markers() -> None:
    data = yaml.safe_load(_text(_ACTION_YML))
    inputs = data["inputs"]
    checked = (
        "model_pin",
        "sarif_upload",
        "allow_pr_target_comments",
        "codex_sandbox",
        "provider_base_url",
        "provider_api_key_env",
        "suggest_eval_add",
        "tracing-to",
    )
    descriptions = {name: " ".join(str(inputs[name]["description"]).split()) for name in checked}
    with_markers = {
        name: description
        for name, description in descriptions.items()
        if re.search(r"#\d+", description) or "see issue" in description.lower()
    }
    assert with_markers == {}, f"inputs still cite issue markers: {with_markers}"
    assert "modelPin" in descriptions["model_pin"]
    assert "docs/trust-policy.md" in descriptions["codex_sandbox"]
    assert "env-var name" in descriptions["provider_api_key_env"].lower()
    assert "LOGFIRE_TOKEN" in descriptions["tracing-to"]
    assert "otel-endpoint" in descriptions["tracing-to"]
    dockerfile = _text(_DOCKERFILE)
    assert "--extra tracing" in dockerfile
    assert "installed in the Action image" in descriptions["tracing-to"]
    from mergecraft.utils.learnings import TRUSTED_AUTHOR_ASSOCIATIONS

    missing_associations = [
        association
        for association in TRUSTED_AUTHOR_ASSOCIATIONS
        if association not in descriptions["allow_pr_target_comments"]
    ]
    assert missing_associations == [], missing_associations


@pytest.mark.xfail(reason="green after W5", strict=True)
def test_tracing_driver_pins_match_agent_cli_manifest() -> None:
    tracing = _text(_TRACING)
    start_marker = "<!-- BEGIN:driver-pins -->"
    end_marker = "<!-- END:driver-pins -->"
    assert start_marker in tracing, "driver-pins block is missing"
    assert end_marker in tracing, "driver-pins block is missing"
    block = tracing[tracing.index(start_marker) : tracing.index(end_marker) + len(end_marker)]
    assert "2.1.226" not in tracing
    dependencies = json.loads(_text(_PACKAGE_JSON))["dependencies"]
    expected = {
        "claude": dependencies["@anthropic-ai/claude-code"],
        "codex": dependencies["@openai/codex"],
        "gemini": dependencies["@google/gemini-cli"],
        "opencode": dependencies["@opencode/cli"],
    }
    missing_rows = [
        f"{driver} {version}"
        for driver, version in expected.items()
        if not re.search(rf"\|\s*`{driver}`\s*\|[^|]*{re.escape(version)}", block)
    ]
    assert missing_rows == [], f"rows missing their pinned version: {missing_rows}"

    import importlib.util
    import sys

    generator = REPO_ROOT / "scripts" / "gen_driver_pins.py"
    assert generator.is_file(), "scripts/gen_driver_pins.py is missing"
    spec = importlib.util.spec_from_file_location("gen_driver_pins_test", generator)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["gen_driver_pins_test"] = module
    spec.loader.exec_module(module)
    assert module.main(["--check"]) == 0

    gen_docs = _text(REPO_ROOT / "scripts" / "gen_docs.py")
    assert "gen_driver_pins" in gen_docs


@pytest.mark.xfail(reason="green after W5", strict=True)
def test_workflows_merge_method_matches_ruleset_expectation() -> None:
    expected = json.loads(_text(_EXPECTATION))
    methods = {
        name: expected["rulesets"][name]["rules"]["pull_request"]["allowed_merge_methods"]
        for name in ("protect-test", "protect-main")
    }
    text = _text(_WORKFLOWS_DOC)
    paragraph = _paragraph(text, "Merge a promotion with a **merge commit**")
    lowered = " ".join(paragraph.lower().split())
    if all(sorted(values) == ["merge"] for values in methods.values()):
        required = ["merge commits only, enforced by the ruleset"]
    else:
        required = ["merge commits are the convention"]
        required.extend(
            method for values in methods.values() for method in values if method != "merge"
        )
    missing = [phrase for phrase in required if phrase not in lowered]
    assert missing == [], f"merge-method wording missing: {missing}"
    assert "squash" in lowered
    assert "rebase" in lowered
