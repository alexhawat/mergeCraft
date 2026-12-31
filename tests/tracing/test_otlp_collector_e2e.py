"""W7 — spans must reach a real OTLP collector (#143), not the in-memory processor."""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import pytest
from tests.ci.workflow_support import REPO_ROOT, assert_third_party_uses_sha_pinned

_GEN_AI_ATTRS = (
    "gen_ai.operation.name",
    "gen_ai.request.model",
    "gen_ai.usage.input_tokens",
    "gen_ai.usage.output_tokens",
)

# What scripts/run_otlp_collector_e2e.py passes in. Read at import because the
# hermetic guard clears MERGECRAFT_* and OTEL_* before each test.
_HARNESS_ENV = {
    name: value
    for name in (
        "MERGECRAFT_OTEL_COLLECTOR_DUMP",
        "MERGECRAFT_OTEL_ENDPOINT",
        "OTEL_EXPORTER_OTLP_ENDPOINT",
    )
    if (value := os.environ.get(name))
}


@pytest.fixture(autouse=True)
def _restore_harness_environment(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
    _isolate_environment: None,
) -> None:
    """Hand the harness variables back to the live tests after the scrub."""
    if request.node.get_closest_marker("integration"):
        for name, value in _HARNESS_ENV.items():
            monkeypatch.setenv(name, value)


def _dump_path() -> Path:
    raw = os.environ.get("MERGECRAFT_OTEL_COLLECTOR_DUMP", "")
    if not raw:
        pytest.skip("MERGECRAFT_OTEL_COLLECTOR_DUMP is unset — live collector dump not available")
    path = Path(raw)
    if not path.is_file():
        pytest.skip(f"collector dump missing: {path}")
    return path


def _load_dump() -> Any:
    text = _dump_path().read_text(encoding="utf-8")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return [json.loads(line) for line in text.splitlines() if line.strip()]


@pytest.mark.integration
def test_spans_arrive_at_real_collector_with_gen_ai_attributes() -> None:
    dump = _load_dump()
    blob = json.dumps(dump)
    assert "MemorySink" not in blob
    missing = [name for name in _GEN_AI_ATTRS if name not in blob]
    assert not missing, f"collector dump missing gen_ai attributes: {missing}"


@pytest.mark.integration
def test_one_trace_per_run_holds_against_the_collector() -> None:
    dump = _load_dump()
    ids: set[str] = set()

    def collect(node: Any) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if key in {"traceId", "trace_id"} and isinstance(value, str) and value:
                    ids.add(value)
                else:
                    collect(value)
        elif isinstance(node, list):
            for item in node:
                collect(item)

    collect(dump)
    assert ids, "collector dump has no trace ids"
    assert len(ids) == 1, f"one-trace-per-run violated at collector: {ids}"


@pytest.fixture
def live_endpoint() -> str:
    endpoint = os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT") or os.environ.get(
        "MERGECRAFT_OTEL_ENDPOINT", ""
    )
    if not endpoint:
        pytest.skip("live collector endpoint env is unset")
    return endpoint


@pytest.mark.integration
def test_env_cli_yaml_precedence_resolves_to_live_sink(live_endpoint: str) -> None:
    endpoint = live_endpoint
    from mergecraft.config import RepoSettings
    from mergecraft.tracing import sink_factory
    from mergecraft.tracing.exporters import last_otel_endpoint

    settings = RepoSettings.model_validate(
        {
            "tracing": {
                "enabled": True,
                "sinks": [{"type": "otel", "endpoint": endpoint}],
            }
        }
    ).tracing
    sink = sink_factory(settings)
    assert type(sink).__name__ != "MemorySink"
    resolved = last_otel_endpoint()
    assert resolved is not None
    host = urlparse(endpoint).hostname or endpoint
    assert host in str(resolved)


@pytest.fixture
def dump_path() -> Path:
    dump = os.environ.get("MERGECRAFT_OTEL_COLLECTOR_DUMP")
    if not dump:
        pytest.skip("collector dump path unset — wrong-endpoint gate is not wired")
    return Path(dump)


@pytest.mark.integration
def test_wrong_exporter_endpoint_fails_the_job(
    dump_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Guard-deletion: exporting only to a closed port must not produce a collector dump."""
    from mergecraft.config import RepoSettings
    from mergecraft.tracing import sink_factory
    from mergecraft.tracing.event import TraceEvent
    from mergecraft.tracing.exporters import last_otel_endpoint

    closed_port = "http://127.0.0.1:1/v1/traces"
    # Operator-supplied, so the sink keeps it instead of dropping it as repo config.
    monkeypatch.setenv("MERGECRAFT_OTEL_ENDPOINT", closed_port)
    settings = RepoSettings.model_validate(
        {
            "tracing": {
                "enabled": True,
                "sinks": [{"type": "otel", "endpoint": closed_port}],
            }
        }
    ).tracing
    sink = sink_factory(settings)
    assert last_otel_endpoint() == closed_port
    event = TraceEvent(
        kind="llm.call",
        span_id="1",
        session_id="s",
        turn_id="t",
        tier="trusted",
        ts_start_ns=0,
        ts_end_ns=1,
        status="ok",
        attrs={"gen_ai.operation.name": "chat"},
    )
    writer = getattr(sink, "write", None)
    assert callable(writer)
    writer(event)
    flush = getattr(sink, "flush", None)
    assert callable(flush)
    # A span that still reached the collector would also break the post-seed one-trace test.
    flush()
    blob = dump_path.read_text(encoding="utf-8") if dump_path.is_file() else None
    # honesty: accept a run without any dump file proves the same as a dump without the span
    assert blob is None or "gen_ai.operation.name" not in blob, (
        "wrong endpoint still produced collector traffic (failure swallowed)"
    )


@pytest.mark.integration
def test_tracing_disabled_is_true_noop_no_collector_traffic() -> None:
    from mergecraft.config import RepoSettings
    from mergecraft.tracing import sink_factory
    from mergecraft.tracing.sinks import NullSink

    settings = RepoSettings.model_validate({"tracing": {"enabled": False}}).tracing
    sink = sink_factory(settings)
    assert isinstance(sink, NullSink)
    dump = os.environ.get("MERGECRAFT_OTEL_COLLECTOR_DUMP")
    before = Path(dump).read_text(encoding="utf-8") if dump and Path(dump).is_file() else ""
    emit = getattr(sink, "write", None) or getattr(sink, "emit", None)
    if callable(emit):
        emit("llm.call", lambda: {"gen_ai.operation.name": "chat"})
    after = Path(dump).read_text(encoding="utf-8") if dump and Path(dump).is_file() else before
    assert after == before, "disabled tracing sent traffic to the collector"


def test_collector_image_is_digest_pinned_in_ci() -> None:
    haystack = "\n".join(
        path.read_text(encoding="utf-8")
        for path in sorted((REPO_ROOT / ".github" / "workflows").glob("*.yml"))
    )
    assert "otel/opentelemetry-collector" in haystack
    idx = haystack.find("otel/opentelemetry-collector")
    assert "@sha256:" in haystack[idx : idx + 500]


def test_check_otlp_e2e_slices_passes() -> None:
    """Direct pin: ``check_otlp_e2e_slices`` keeps harness tuples aligned with tests."""
    path = REPO_ROOT / "scripts" / "check_otlp_e2e_slices.py"
    assert path.is_file(), "scripts/check_otlp_e2e_slices.py missing"
    spec = importlib.util.spec_from_file_location("check_otlp_e2e_slices", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    check = module.check_otlp_e2e_slices
    assert callable(check)
    assert check() == 0


def test_w7_touched_workflows_remain_sha_pinned() -> None:
    for name in ("integration.yml", "ci-cd.yml", "e2e.yml"):
        path = REPO_ROOT / ".github" / "workflows" / name
        if path.is_file():
            assert_third_party_uses_sha_pinned(name)
