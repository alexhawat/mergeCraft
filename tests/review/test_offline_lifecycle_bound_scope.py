"""The offline CLI run hides bound credential names for the whole engine call (D10).

``_execute_offline_lifecycle`` enters ``bound_credential_env_scope`` around
``runner.run``: a child built while the engine runs cannot read a name the
settings bind, and the name is re-admitted when the run returns. Driving the
real lifecycle pins the scope's placement — moving it inside a single attempt
(or deleting it) lets the engine see the name and fails this test.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from mergecraft.review.engine import ReviewEngine, ReviewEngineResult
from mergecraft.review.offline_result import OfflineReviewResult

A = "anthropic/claude-sonnet"
SOURCE = "REVIEW_KEY_0"
VALUE = "slot-key-0-DO-NOT-LEAK"


class _RecordingRunner(ReviewEngine[OfflineReviewResult]):
    """Record the filtered environment the engine sees, then publish a minimal result."""

    def __init__(self) -> None:
        super().__init__()
        self.filtered: dict[str, str] | None = None

    async def run(
        self,
        driver: Any,
        /,
        *,
        timeouts: Any = None,
        on_timeout: Any = None,
    ) -> ReviewEngineResult[OfflineReviewResult]:
        from mergecraft.utils.secrets import filter_env

        self.filtered = filter_env()
        return ReviewEngineResult(
            snapshot=self.snapshot,
            stages=self.stages,
            stages_ran=(),
            output=OfflineReviewResult(success=True),
        )


def _settings() -> Any:
    from mergecraft.config.settings import RepoSettings

    return RepoSettings.model_validate(
        {
            "models": [A],
            "agents": {
                "reviewer": {
                    "role": "reviewer",
                    "modelChain": [A],
                    "credentialEnv": [SOURCE],
                }
            },
        }
    )


def _driver(cwd: Path) -> Any:
    """Build the smallest real offline driver the lifecycle reads."""
    from mergecraft.offline_review import _OfflineDiffReviewRun
    from mergecraft.utils.run_bounds import resolve_run_bounds
    from mergecraft.utils.source_resolve import ResolvedWorkspace, SourceResolverSpec

    return _OfflineDiffReviewRun(
        cwd=cwd,
        workspace=ResolvedWorkspace(cwd=cwd, git_common_dir=None, cloned=False),
        spec=SourceResolverSpec(cwd=cwd),
        out_dir=cwd,
        diff_file=None,
        trust_tier="trusted",
        run_bounds=resolve_run_bounds(),
        analyzers_enabled=False,
        json_path=None,
        prompt_extra=None,
        dry_run=False,
        model=None,
        evidence_packet_path=None,
        on_finding=None,
        read_cache=False,
    )


@pytest.mark.asyncio
async def test_the_offline_lifecycle_hides_a_bound_name_for_the_engine_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A bound name is absent inside ``runner.run`` and re-admitted afterwards."""
    from mergecraft.jev.cost import TokenBudget
    from mergecraft.offline_review import _execute_offline_lifecycle
    from mergecraft.utils.secrets import clear_env_allowlist, filter_env, set_env_allowlist

    monkeypatch.setenv(SOURCE, VALUE)
    set_env_allowlist(SOURCE)
    try:
        assert SOURCE in filter_env(), "the allowlist admits the name outside the run"
        runner = _RecordingRunner()
        result = await _execute_offline_lifecycle(
            runner,
            _driver(tmp_path),
            settings=_settings(),
            provider_budget=TokenBudget(max_tokens=1000),
        )
        after = filter_env()
    finally:
        clear_env_allowlist()

    assert result.success is True, result.error
    assert runner.filtered is not None, "the engine never ran"
    assert SOURCE not in runner.filtered, "a bound name reached the engine's environment"
    assert SOURCE in after, "the run-level scope must re-admit the name when it returns"
