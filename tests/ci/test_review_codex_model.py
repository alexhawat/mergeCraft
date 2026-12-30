"""The Codex backup in ``mergecraft.yml`` names a model that a ChatGPT login can use.

The backup signs in with ``CODEX_AUTH_JSON``. OpenAI removed gpt-5.6-terra from ChatGPT
logins, so every backup review failed before it read the pull request.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from mergecraft.agents.verifier import JUDGE_MODEL_ENV_VAR, configured_judge_model
from mergecraft.models import resolve_model_slug
from tests.ci.workflow_support import job, load_workflow

if TYPE_CHECKING:
    import pytest

#: Models Codex refuses with "not supported when using Codex with a ChatGPT account".
_REFUSED_FOR_CHATGPT_LOGIN = {"openai/gpt-5.6-terra"}


def _codex_step() -> dict[str, Any]:
    steps = job(load_workflow("mergecraft.yml"), "review-codex")["steps"]
    found = [step for step in steps if step.get("id") == "mergecraft_codex"]
    assert len(found) == 1, f"expected one mergecraft_codex step, got {len(found)}"
    return found[0]


def test_codex_backup_model_is_available_to_a_chatgpt_login() -> None:
    model = str(_codex_step()["with"]["model"])
    assert model.startswith("openai/"), model
    resolved = resolve_model_slug(model) or model
    assert resolved not in _REFUSED_FOR_CHATGPT_LOGIN, (
        f"{model} resolves to {resolved}, which Codex refuses with a ChatGPT login"
    )


def test_codex_backup_records_its_own_model_as_the_judge(monkeypatch: pytest.MonkeyPatch) -> None:
    """mergeCraft ignores a judge model that is not in its catalog, so ask the real resolver."""
    step = _codex_step()
    monkeypatch.setenv(JUDGE_MODEL_ENV_VAR, step["env"]["MERGECRAFT_JUDGE_MODEL"])
    assert configured_judge_model() == step["with"]["model"]
