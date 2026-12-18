"""A run's root tracer closes its sink once at the end of a CLI or Action run.

D11: the single place where a run's root tracer closes calls the sink's
``flush()`` once, for the offline review and the Action run alike. A flush
failure is logged and never changes the run outcome.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from loguru import logger


class _RecordingSink:
    def __init__(self) -> None:
        self.events: list[Any] = []
        self.flush_calls = 0
        self.flushed_after_events = 0

    def write(self, event: Any) -> None:
        self.events.append(event)

    def flush(self) -> None:
        self.flush_calls += 1
        self.flushed_after_events = len(self.events)


class _RaisingFlushSink(_RecordingSink):
    def flush(self) -> None:
        super().flush()
        raise RuntimeError("flush boom")


def _capture_warnings() -> tuple[list[str], int]:
    messages: list[str] = []
    sink_id = logger.add(
        lambda message: messages.append(message.record["message"]), level="WARNING"
    )
    return messages, sink_id


async def _offline_review(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sink: Any) -> Any:
    import mergecraft.offline_review as offline_mod
    from mergecraft.config.settings import RepoSettings
    from mergecraft.tracing.tracer import reset_process_tracer_cache
    from mergecraft.utils.offline_diff import DiffMaterialization
    from mergecraft.utils.source_resolve import ResolvedWorkspace, SourceResolverSpec

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".git").mkdir()
    settings = RepoSettings.model_validate(
        {
            "tracing": {"enabled": True, "sinks": [{"type": "memory"}]},
            "analyzers": {"enabled": False},
        }
    )
    monkeypatch.setattr(offline_mod, "load_repo_settings", lambda **_kwargs: settings)
    monkeypatch.setattr(offline_mod, "resolve_offline_review_trust_tier", lambda **_: "trusted")
    monkeypatch.setattr(offline_mod, "apply_cli_trust_tier_env", lambda _tier: {})
    monkeypatch.setattr(offline_mod, "_apply_tracing_cli_overrides", lambda _args: {})
    monkeypatch.setattr(
        "mergecraft.evidence.run_manifest.apply_local_telemetry_defaults",
        lambda **_kwargs: {},
    )

    def _materialize(
        _workspace: ResolvedWorkspace,
        *,
        spec: SourceResolverSpec,
        out_dir: Path,
        diff_file: Path | None = None,
    ) -> DiffMaterialization:
        del spec, diff_file
        path = out_dir / "review.diff"
        path.write_text("diff --git a/a.py b/a.py\n+print(1)\n", encoding="utf-8")
        return DiffMaterialization(path=path, base_ref="HEAD", line_count=2, empty=False)

    monkeypatch.setattr(offline_mod, "materialize_resolved_diff", _materialize)

    async def _review(**_kwargs: Any) -> Any:
        return offline_mod.OfflineReviewResult(
            success=True,
            output="reviewed",
            outcome=offline_mod.RunOutcome.passed,
        )

    monkeypatch.setattr(offline_mod, "run_offline_agent_review", _review)
    monkeypatch.setattr("mergecraft.tracing.tracer.claim_sink", lambda _settings: sink)
    for key in ("MERGECRAFT_TRACE_ID", "MERGECRAFT_TRACE_SESSION_ID", "GITHUB_RUN_ID"):
        monkeypatch.delenv(key, raising=False)
    reset_process_tracer_cache()
    workspace = ResolvedWorkspace(cwd=repo, git_common_dir=repo / ".git", cloned=False)
    spec = SourceResolverSpec(cwd=repo, invocation_root=repo)
    try:
        return await offline_mod._run_offline_diff_review(
            cwd=repo,
            workspace=workspace,
            spec=spec,
            review_root=repo,
        )
    finally:
        reset_process_tracer_cache()


async def _action_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sink: Any) -> Any:
    from tests.support.run_main_harness import FakeAgent, run_main_for_test

    import mergecraft.tracing.tracer as tracer_mod
    from mergecraft.config.settings import RepoSettings

    settings = RepoSettings.model_validate(
        {"tracing": {"enabled": True, "sinks": [{"type": "memory"}]}}
    )
    monkeypatch.setattr(tracer_mod, "claim_sink", lambda _settings: sink)
    tracer_mod.reset_process_tracer_cache()
    try:
        record = await run_main_for_test(
            monkeypatch=monkeypatch,
            tmp_path=tmp_path,
            settings=settings,
            event_name="workflow_dispatch",
            event_payload={"action": "workflow_dispatch"},
            agent=FakeAgent(),
        )
    finally:
        tracer_mod.reset_process_tracer_cache()
    return record


@pytest.mark.xfail(reason="green after W3", strict=True)
@pytest.mark.asyncio
async def test_offline_review_flushes_recording_sink_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sink = _RecordingSink()
    result = await _offline_review(tmp_path, monkeypatch, sink)

    assert result.success is True
    assert sink.events, "the offline review should have emitted events"
    assert sink.flush_calls == 1, f"sink flushed {sink.flush_calls} times"
    assert sink.flushed_after_events == len(sink.events)


@pytest.mark.xfail(reason="green after W3", strict=True)
@pytest.mark.asyncio
async def test_action_run_flushes_recording_sink_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sink = _RecordingSink()
    record = await _action_run(tmp_path, monkeypatch, sink)

    assert record.raised is None
    assert record.result is not None
    assert record.result.success is True
    assert sink.events, "the Action run should have emitted events"
    assert sink.flush_calls == 1, f"sink flushed {sink.flush_calls} times"
    assert sink.flushed_after_events == len(sink.events)


@pytest.mark.xfail(reason="green after W3", strict=True)
@pytest.mark.asyncio
async def test_offline_review_flush_failure_leaves_outcome_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sink = _RaisingFlushSink()
    messages, sink_id = _capture_warnings()
    try:
        result = await _offline_review(tmp_path, monkeypatch, sink)
    finally:
        logger.remove(sink_id)

    assert result.success is True
    assert result.outcome == "passed"
    assert sink.flush_calls == 1
    assert any("flush" in message.lower() and "flush boom" in message for message in messages)


@pytest.mark.xfail(reason="green after W3", strict=True)
@pytest.mark.asyncio
async def test_action_run_flush_failure_leaves_outcome_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sink = _RaisingFlushSink()
    messages, sink_id = _capture_warnings()
    try:
        record = await _action_run(tmp_path, monkeypatch, sink)
    finally:
        logger.remove(sink_id)

    assert record.raised is None
    assert record.result is not None
    assert record.result.success is True
    assert sink.flush_calls == 1
    assert any("flush" in message.lower() and "flush boom" in message for message in messages)
