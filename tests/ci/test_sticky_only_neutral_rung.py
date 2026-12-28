"""#1078 — only the rung a fallback replaces may suppress its formal review.

The OpenCode Go step is non-terminal when Codex is available, so it receives
``MERGECRAFT_STICKY_ONLY_NEUTRAL``. Codex is the last rung, so it must not carry the
flag: suppressing its formal review would leave the PR with no review.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from tests.ci.support_self_review_cascade import step_by_id

if TYPE_CHECKING:
    from typing import Any

_VARIABLE = "MERGECRAFT_STICKY_ONLY_NEUTRAL"


def _env(step_id: str) -> dict[str, Any]:
    env = step_by_id(step_id).get("env")
    assert isinstance(env, dict), f"{step_id} must declare an env mapping"
    return env


def test_the_opencode_go_rung_is_sticky_only_when_codex_is_available() -> None:
    env = _env("mergecraft_opencode_go")
    assert env.get(_VARIABLE) == "${{ env.HAS_CODEX }}"


def test_the_terminal_rung_never_sets_the_sticky_only_flag() -> None:
    assert _VARIABLE not in _env("mergecraft_codex"), (
        "Codex decides the run when its verdict is neutral; suppressing its "
        "formal review would publish nothing"
    )
