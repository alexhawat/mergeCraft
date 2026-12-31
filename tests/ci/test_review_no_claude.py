"""No job in ``mergecraft.yml`` reviews with a Claude model or receives a Claude credential.

The Sonnet backstop and the advisory Sonnet reviewer were both removed. Every review
now runs on DeepSeek through OpenCode Go, with Codex as the only fallback.
"""

from __future__ import annotations

import json

from tests.ci.workflow_support import load_workflow

_ACTION = "alexhawat/mergeCraft@"
_ALLOWED_PROVIDERS = {"opencode-go", "openai"}


def test_review_workflow_passes_no_claude_credential() -> None:
    parsed = json.dumps(load_workflow("mergecraft.yml"), default=str)
    for name in ("ANTHROPIC_", "CLAUDE_CODE_"):
        assert name not in parsed, f"mergecraft.yml must not reference a {name}* credential"


def test_every_review_step_names_a_non_claude_model() -> None:
    jobs = load_workflow("mergecraft.yml")["jobs"]
    models = {
        f"{name}/{step.get('id')}": str((step.get("with") or {}).get("model") or "")
        for name, block in jobs.items()
        for step in block.get("steps") or []
        if str(step.get("uses") or "").startswith(_ACTION)
    }
    assert models, "mergecraft.yml has no mergeCraft review step"
    unexpected = {
        name: model
        for name, model in models.items()
        if model.split("/", 1)[0] not in _ALLOWED_PROVIDERS
    }
    assert unexpected == {}, "every review step must pin a DeepSeek or OpenAI model"
