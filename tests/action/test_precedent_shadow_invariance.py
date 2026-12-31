"""A review is the same with ``review.precedent.mode`` at ``off`` and at ``shadow``.

One recorded run is replayed under both settings through the real finalize and
publish code, followed by the step that writes the artifact. What reached GitHub,
the evidence packet and the checks are then compared byte for byte.
"""

from __future__ import annotations

import copy
import json
import re
import shutil
import sqlite3
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from loguru import logger
from tests.history.precedent_support import (
    PULL,
    agent_finding,
    module,
    publish_on,
    pull_request_event,
)
from tests.history.query_support import (
    RETRY_PATH,
    RETRY_TEXT,
    build_index,
    demo_records,
    finding,
    record,
)
from tests.support.finalize_harness import run_finalize
from tests.support.publication import (
    HEAD_SHA,
    RecordingReviewGitHub,
    publication_ctx,
    submit_verdict,
)
from tests.support.publication import finding as published_finding
from tests.support.run_main_harness import FakeAgent, run_main_for_test

import mergecraft.main as main_mod
from mergecraft.action import review_publish
from mergecraft.agents.shared import AgentResult
from mergecraft.config.settings import RepoSettings
from mergecraft.config.settings_snapshot import capture_run_scope_snapshot

if TYPE_CHECKING:
    from collections.abc import Iterator

_CALL_SITE = "mergecraft.action.review_precedent"
_LOOKUP = "mergecraft.history.precedent"
_FINDINGS = ("The retry budget is never reset.", "The timeout is read twice.")
# The two things that differ between any two runs: the time of day, also where it is
# percent-encoded in a ledger marker, and how long the publish phase took.
_CLOCK = re.compile(
    r"\d{4}-\d{2}-\d{2}T\d{2}(?::|%3A)\d{2}(?::|%3A)\d{2}(?:\.\d+)?(?:Z|\+00:00)"
    r"|(?<=\"publish\": )\d+\.\d+"
)


@dataclass
class _Replay:
    """Everything one replay produced, as text with only the clock removed."""

    posted: str
    ledger: str
    packet: str
    checks: str
    result: str
    artifact: Path


def _settings(mode: str) -> RepoSettings:
    return RepoSettings.model_validate({"review": {"precedent": {"mode": mode}}})


def _earlier_finding() -> Any:
    """An earlier finding that was rejected, on the path and with the text of this one."""
    return finding(
        "src/app.py", _FINDINGS[0], pull=9, comment=901, state="disputed", outcome="rejected"
    )


def _directories(root: Path, index: str) -> tuple[Path, Path]:
    """Create one replay's runner temp and work directories, with its restored index."""
    runner_temp, work = root / "runner-temp", root / "work"
    work.mkdir(parents=True)
    restored = runner_temp / "mergecraft" / "history" / "index.sqlite3"
    restored.parent.mkdir(parents=True)
    if index == "valid":
        build_index(restored, [*demo_records()[:2], record(9, _earlier_finding())])
    elif index == "corrupt":
        restored.write_bytes(b"SQLite format 3\x00 but not really")
    return runner_temp, work


async def _replay(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    *,
    verdict: Any = "request_changes",
    index: str = "valid",
    trust_tier: Any = "trusted",
) -> _Replay:
    root = tmp_path / "run"
    runner_temp, work = _directories(root, index)
    for name, value in {
        "GITHUB_ACTIONS": "true",
        "RUNNER_TEMP": str(runner_temp),
        "MERGECRAFT_HISTORY_STATUS": "valid" if index != "absent" else "",
    }.items():
        monkeypatch.setenv(name, value)

    github = RecordingReviewGitHub()
    ctx = publication_ctx(work, github=github, trust_tier=trust_tier, pr_approve_enabled=True)
    ctx.tool_state.evidence_run_id = "recorded"  # otherwise a fresh random one per run
    settings = _settings(mode)
    capture_run_scope_snapshot(ctx, root=work, settings=settings, operator_owned=True)
    rows = [published_finding(text, line=12 + at) for at, text in enumerate(_FINDINGS)]
    await submit_verdict(ctx, verdict, rows if verdict == "request_changes" else [])
    with monkeypatch.context() as patched:
        done = await run_finalize(
            ctx,
            monkeypatch=patched,
            settings=settings,
            real_publish=True,
            real_emission=True,
        )
    run = main_mod.RunContext(
        settings=settings,
        tool_context=ctx,
        tool_state=ctx.tool_state,
        tmpdir=ctx.tmpdir,
        gh_event=pull_request_event(),
        trust_tier=trust_tier,
        settings_snapshot_operator_owned=True,
    )
    await module(_CALL_SITE).record_precedent_shadow(run)

    def plain(value: Any) -> str:
        text = value if isinstance(value, str) else json.dumps(value, default=str, sort_keys=True)
        return _CLOCK.sub("<clock>", text)

    checks = [
        {key: item for key, item in call.items() if key != "packet"}
        | {"decision": call["packet"].decision.model_dump(mode="json")}
        for call in done.publish_calls
    ]
    packets = list((runner_temp / "mergecraft").glob("*-merge-evidence-packet.json"))
    assert len(packets) == 1
    assert github.review_payloads
    assert ctx.tool_state.review is not None
    assert ctx.tool_state.review.reviewed_sha == HEAD_SHA
    replay = _Replay(
        posted=plain([github.review_payloads, github.review_bodies, github.review_updates]),
        ledger=plain(repr(ctx.tool_state.finding_ledger)),
        packet=plain(packets[0].read_text(encoding="utf-8")),
        checks=plain(checks),
        result=plain(repr(done.result)),
        artifact=tmp_path / f"{mode}-runner-temp" / "mergecraft" / "precedent-shadow.json",
    )
    # The next replay uses the same paths, so none needs to be edited out.
    runner_temp.rename(tmp_path / f"{mode}-runner-temp")
    shutil.rmtree(root)
    return replay


@pytest.fixture
def warnings() -> Iterator[list[str]]:
    lines: list[str] = []
    sink = logger.add(lines.append, level="WARNING", format="{message}")
    yield lines
    logger.remove(sink)


async def _pair(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **options: Any) -> list[_Replay]:
    return [await _replay(tmp_path, monkeypatch, mode, **options) for mode in ("off", "shadow")]


class _ReadingAgent(FakeAgent):
    """A scripted agent that keeps the instructions it was given."""

    def __init__(self) -> None:
        super().__init__(selected_mode="Review")
        self.seen: list[str] = []

    async def run(self, ctx: Any) -> AgentResult:
        self.seen.append(repr(ctx.instructions))
        return await super().run(ctx)


async def test_prompt_and_verifier_brief_bytes_equal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mergecraft.mcp.verification import verify_agent_findings_tool

    module(_CALL_SITE)
    prompts: list[str] = []
    briefs: list[str] = []
    for mode in ("off", "shadow"):
        root = tmp_path / "run"
        root.mkdir()
        agent = _ReadingAgent()
        with monkeypatch.context() as patched:
            await run_main_for_test(
                monkeypatch=patched, tmp_path=root, settings=_settings(mode), agent=agent
            )
        assert len(agent.seen) == 1
        prompts.append(agent.seen[0])
        work = root / "verify"
        work.mkdir()
        ctx = publication_ctx(work, github=RecordingReviewGitHub(), trust_tier="trusted")
        from mergecraft.mcp.tool_state import AnalyzerRunState

        ctx.tool_state.analyzer_run = AnalyzerRunState(ran=True)
        capture_run_scope_snapshot(ctx, root=work, settings=_settings(mode), operator_owned=True)
        planned = await verify_agent_findings_tool(ctx).execute(
            {"findings": [published_finding(text) for text in _FINDINGS]}
        )
        text = str(planned.content[0]["text"])
        assert _FINDINGS[0] in text
        briefs.append(text)
        shutil.rmtree(root)
    assert len(prompts[0]) > 1_000
    assert prompts[0] == prompts[1]
    assert briefs[0] == briefs[1]


async def test_review_body_inline_comments_and_ledger_equal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    off, shadow = await _pair(tmp_path, monkeypatch)
    assert _FINDINGS[0] in off.posted
    assert "mergecraft-ledger" in off.posted
    assert off.posted == shadow.posted
    assert off.ledger == shadow.ledger


async def test_evidence_packet_equal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    off, shadow = await _pair(tmp_path, monkeypatch)
    assert _FINDINGS[1] in off.packet
    assert off.packet == shadow.packet


@pytest.mark.parametrize(
    ("verdict", "conclusion"), [("request_changes", "failure"), ("approve", "success")]
)
async def test_approval_conclusion_equal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, verdict: str, conclusion: str
) -> None:
    """Also when the only precedent says the same finding was rejected before."""
    off, shadow = await _pair(tmp_path, monkeypatch, verdict=verdict)
    assert f'"verdict": "{conclusion}"' in off.checks
    assert off.checks == shadow.checks
    assert off.result == shadow.result


async def test_shadow_writes_artifact_and_off_writes_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    off, shadow = await _pair(tmp_path, monkeypatch)
    assert not off.artifact.exists()
    artifact = json.loads(shadow.artifact.read_text(encoding="utf-8"))
    assert artifact["skipped"] is None
    assert len(artifact["findings"]) == len(_FINDINGS)
    assert artifact["findings"][0]["precedents"][0]["outcome"] == "rejected"
    assert _FINDINGS[0] in shadow.posted, "a rejected precedent does not hide a finding"


@pytest.mark.parametrize(
    ("options", "reason"),
    [
        ({"trust_tier": "untrusted"}, "untrusted_tier"),
        ({"index": "absent"}, "index_unavailable"),
        ({"index": "corrupt"}, "index_unavailable"),
    ],
)
async def test_skips_change_nothing_either(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, options: dict[str, Any], reason: str
) -> None:
    off, shadow = await _pair(tmp_path, monkeypatch, **options)
    assert json.loads(shadow.artifact.read_text(encoding="utf-8"))["skipped"] == reason
    for field in ("posted", "ledger", "packet", "checks", "result"):
        assert getattr(off, field) == getattr(shadow, field), field


async def test_precedent_failure_leaves_run_outcome_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, warnings: list[str]
) -> None:
    lookup = module(_LOOKUP)

    def fail(*_args: Any, **_kwargs: Any) -> None:
        msg = "synthetic"
        raise MemoryError(msg)

    monkeypatch.setattr(lookup, "record_precedent", fail)
    off, shadow = await _pair(tmp_path, monkeypatch)
    assert not shadow.artifact.exists()
    assert len([line for line in warnings if "MemoryError" in line]) == 1
    assert (off.checks, off.result) == (shadow.checks, shadow.result)


async def test_recording_changes_no_run_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.history.precedent_support import precedent_run

    run = precedent_run(tmp_path, monkeypatch)
    before = copy.deepcopy(run.tool_state)
    await module(_CALL_SITE).record_precedent_shadow(run)
    assert repr(run.tool_state) == repr(before)


async def test_off_mode_never_imports_or_opens_the_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, warnings: list[str]
) -> None:
    from tests.history.precedent_support import precedent_run

    call_site = module(_CALL_SITE)
    runs = {}
    for mode in ("off", "shadow"):
        root = tmp_path / mode
        root.mkdir()
        runs[mode] = precedent_run(root, monkeypatch, mode=mode)

    def refuse(*_args: Any, **_kwargs: Any) -> None:
        msg = "the index was opened"
        raise AssertionError(msg)

    monkeypatch.setattr(sqlite3, "connect", refuse)
    for name in [item for item in sys.modules if item.startswith("mergecraft.history")]:
        # ``None`` makes an import of the module fail.
        monkeypatch.setitem(sys.modules, name, None)
    await call_site.record_precedent_shadow(runs["off"])
    assert warnings == []
    await call_site.record_precedent_shadow(runs["shadow"])
    assert len(warnings) == 1, "the control: shadow mode does need the package"


async def test_entry_point_records_after_the_checks_and_returns_the_same_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    call_site = module(_CALL_SITE)
    seen: list[tuple[str, bool, bool]] = []
    reported: list[str] = []

    async def spy(run: Any) -> None:
        seen.append((run.settings.review.precedent.mode, run.publish_started, bool(reported)))

    async def report(*_args: Any, **_kwargs: Any) -> None:
        reported.append("checks")

    results = []
    for mode in ("off", "shadow"):
        root = tmp_path / mode
        root.mkdir()
        reported.clear()
        with monkeypatch.context() as patched:
            patched.setattr(call_site, "record_precedent_shadow", spy)
            patched.setattr("tests.support.run_main_harness.FakeTokenRef.aclose", report)
            done = await run_main_for_test(
                monkeypatch=patched,
                tmp_path=root,
                settings=_settings(mode),
                agent=FakeAgent(selected_mode="Review"),
            )
        assert done.report_status_calls
        assert reported == ["checks"]
        results.append(repr(done.result).replace(str(root), "<root>"))
    assert seen == [("off", True, False), ("shadow", True, False)], "published, not yet cleaned up"
    assert results[0] == results[1]


async def _publish_record(*, ctx: Any, **_kwargs: Any) -> None:
    """Stand in for the formal review: the run holds its receipt afterwards."""
    publish_on(ctx.tool_state, agent_finding(RETRY_PATH, RETRY_TEXT))


@pytest.mark.parametrize(
    ("self_review", "fork", "skipped"),
    [("full", False, None), ("off", False, "untrusted_tier"), ("full", True, "untrusted_tier")],
)
async def test_whole_run_resolves_the_tier_and_writes_the_record(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    self_review: str,
    fork: bool,
    skipped: str | None,
) -> None:
    """The tier comes from the run's own trust resolution, not from a test."""
    module(_CALL_SITE)
    settings = RepoSettings.model_validate(
        {"review": {"precedent": {"mode": "shadow"}}, "trust": {"selfReview": self_review}}
    )
    history = tmp_path / "history"
    build_index(history / "index.sqlite3", demo_records())
    monkeypatch.setattr(review_publish, "publish_deterministic_record", _publish_record)
    await run_main_for_test(
        monkeypatch=monkeypatch,
        tmp_path=tmp_path,
        settings=settings,
        agent=FakeAgent(selected_mode="Review"),
        event_name="pull_request_target",
        event_payload=pull_request_event(fork=fork),
        env={
            "GITHUB_ACTIONS": "true",
            "MERGECRAFT_HISTORY_DIR": str(history),
            "MERGECRAFT_HISTORY_STATUS": "valid",
        },
    )
    written = tmp_path / "runner-temp" / "mergecraft" / "precedent-shadow.json"
    artifact = json.loads(written.read_text(encoding="utf-8"))
    assert artifact["skipped"] == skipped
    assert artifact["pull_request"] == PULL
    assert len(artifact["findings"]) == (1 if skipped is None else 0)
