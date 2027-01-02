"""UI proof gate (#ui-proof)."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import pytest

if TYPE_CHECKING:
    from mergecraft.scm.protocol import ScmProvider

from mergecraft.agents.gates import blocking_findings
from mergecraft.config.settings import RepoSettings, UiProofSettings
from mergecraft.review.ui_proof import (
    evaluate_ui_proof,
    parse_evidence_blocks,
    sha_matches_stored,
    ui_paths_in_change,
    ui_proof_evidence_summary_line,
    ui_proof_finding,
    ui_proof_findings_for_run,
)
from mergecraft.review.ui_proof_gate import (
    ensure_ui_proof_evaluated,
    record_ui_proof_comment_sources,
)

_HEAD = "a" * 40
_OTHER = "b" * 40


def _settings(**kwargs: object) -> UiProofSettings:
    return UiProofSettings.model_validate({"enabled": True, **kwargs})


def test_config_defaults_disabled() -> None:
    repo = RepoSettings.model_validate({})
    assert repo.ui_proof.enabled is False
    assert repo.ui_proof.severity == "advisory"
    assert repo.ui_proof.paths == []
    assert repo.ui_proof.exempt_labels == []


def test_ui_path_glob_match() -> None:
    settings = _settings(paths=["**/widgets/**"])
    matched = ui_paths_in_change(["src/widgets/Panel.tsx"], settings)
    assert matched == ("src/widgets/Panel.tsx",)
    assert ui_paths_in_change(["src/server.py"], settings) == ()


def test_default_globs_when_paths_empty() -> None:
    settings = _settings()
    assert ui_paths_in_change(["app/components/Nav.tsx"], settings)


def test_sha_match_requires_full_length() -> None:
    assert sha_matches_stored(stored=_HEAD, head_sha=_HEAD.upper())
    assert not sha_matches_stored(stored=_HEAD[:7], head_sha=_HEAD)


def test_malformed_video_url_is_not_visual_proof() -> None:
    body = f"Evidence:\nhead_sha: {_HEAD}\nvideo: https://evil.test/x.mp4) evil text\n"
    evaluation = evaluate_ui_proof(
        settings=_settings(),
        changed_paths=["ui/page.tsx"],
        head_sha=_HEAD,
        pr_body=body,
        comment_bodies=(),
        labels=(),
    )
    assert evaluation.status == "missing"


def test_non_link_video_value_counts_as_missing_proof() -> None:
    body = f"Evidence:\nhead_sha: {_HEAD}\nvideo: pending\n"
    evaluation = evaluate_ui_proof(
        settings=_settings(),
        changed_paths=["src/components/X.tsx"],
        head_sha=_HEAD,
        pr_body=body,
        comment_bodies=(),
        labels=(),
    )
    assert evaluation.status == "missing"


def test_steps_text_without_url_does_not_satisfy_gate() -> None:
    body = f"Evidence:\nhead_sha: {_HEAD}\nsteps: screen recording of the settings page\n"
    evaluation = evaluate_ui_proof(
        settings=_settings(),
        changed_paths=["ui/page.tsx"],
        head_sha=_HEAD,
        pr_body=body,
        comment_bodies=(),
        labels=(),
    )
    assert evaluation.status == "missing"


def test_proof_in_issue_comment_body() -> None:
    comment = f"Evidence:\nhead_sha: {_HEAD}\nvideo: https://example.com/a.mp4\n"
    evaluation = evaluate_ui_proof(
        settings=_settings(),
        changed_paths=["ui/page.tsx"],
        head_sha=_HEAD,
        pr_body="No proof in the description.",
        comment_bodies=(comment,),
        labels=(),
    )
    assert evaluation.status == "valid"


def test_valid_proof_no_finding() -> None:
    body = f"Evidence:\nhead_sha: {_HEAD}\nvideo: https://example.com/a.mp4\n"
    evaluation = evaluate_ui_proof(
        settings=_settings(),
        changed_paths=["src/components/X.tsx"],
        head_sha=_HEAD,
        pr_body=body,
        comment_bodies=(),
        labels=(),
    )
    assert evaluation.status == "valid"
    assert ui_proof_findings_for_run(evaluation, settings=_settings()) == []


def test_stale_proof_finding() -> None:
    body = f"Evidence:\nhead_sha: {_OTHER}\nscreenshot: https://example.com/a.png\n"
    settings = _settings()
    evaluation = evaluate_ui_proof(
        settings=settings,
        changed_paths=["ui/page.tsx"],
        head_sha=_HEAD,
        pr_body=body,
        comment_bodies=(),
        labels=(),
    )
    assert evaluation.status == "stale"
    rows = ui_proof_findings_for_run(evaluation, settings=settings)
    assert len(rows) == 1
    assert rows[0].rule_id == "ui-proof-stale"


def test_missing_proof_finding() -> None:
    settings = _settings()
    evaluation = evaluate_ui_proof(
        settings=settings,
        changed_paths=["ui/page.tsx"],
        head_sha=_HEAD,
        pr_body="No proof here.",
        comment_bodies=(),
        labels=(),
    )
    assert evaluation.status == "missing"
    rows = ui_proof_findings_for_run(evaluation, settings=settings)
    assert rows[0].rule_id == "ui-proof-missing"


def test_exempt_label_skips_gate() -> None:
    evaluation = evaluate_ui_proof(
        settings=_settings(exemptLabels=["no-ui-proof"]),
        changed_paths=["ui/page.tsx"],
        head_sha=_HEAD,
        pr_body=None,
        comment_bodies=(),
        labels=["no-ui-proof"],
    )
    assert evaluation.status == "exempt"
    assert ui_proof_findings_for_run(evaluation, settings=_settings()) == []


def test_blocking_severity() -> None:
    settings = _settings(severity="blocking")
    evaluation = evaluate_ui_proof(
        settings=settings,
        changed_paths=["ui/page.tsx"],
        head_sha=_HEAD,
        pr_body="",
        comment_bodies=(),
        labels=(),
    )
    finding = ui_proof_finding(evaluation, settings=settings)
    assert finding is not None
    assert finding.severity == "Major"
    assert blocking_findings([finding])


def test_advisory_severity_not_blocking() -> None:
    settings = _settings(severity="advisory")
    evaluation = evaluate_ui_proof(
        settings=settings,
        changed_paths=["ui/page.tsx"],
        head_sha=_HEAD,
        pr_body="",
        comment_bodies=(),
        labels=(),
    )
    finding = ui_proof_finding(evaluation, settings=settings)
    assert finding is not None
    assert finding.severity == "Minor"
    assert blocking_findings([finding]) == []


def test_evidence_summary_line_rendering() -> None:
    settings = _settings()
    evaluation = evaluate_ui_proof(
        settings=settings,
        changed_paths=["ui/page.tsx"],
        head_sha=_HEAD,
        pr_body=f"Evidence:\nhead_sha: {_HEAD}\nvideo: https://example.com/demo.mp4\n",
        comment_bodies=(),
        labels=(),
    )
    line = ui_proof_evidence_summary_line(evaluation)
    assert line is not None
    assert "Evidence:" in line
    assert "demo.mp4" in line
    assert _HEAD in line


def test_parse_evidence_blocks_multiple() -> None:
    text = (
        "intro\n\nEvidence:\nhead_sha: abcdef0123456789abcdef0123456789abcdef0123\n"
        "screenshot: https://x.test/a.png\n\nLater\n\nEvidence:\nhead_sha: "
        "fedcba0987654321fedcba0987654321fedcba0987\nvideo: https://x.test/b.mp4\n"
    )
    blocks = parse_evidence_blocks(text)
    assert len(blocks) == 2
    assert blocks[0][0].screenshots[0].endswith("a.png")


@pytest.mark.asyncio
async def test_record_ui_proof_lists_comments_via_params(monkeypatch, tmp_path: Path) -> None:
    from mergecraft import main as main_mod
    from mergecraft.mcp.context import PayloadEvent, RepoIdentity, ResolvedPayload, ToolContext
    from mergecraft.mcp.tool_state import init_tool_state
    from mergecraft.modes import compute_modes

    calls: list[dict[str, Any]] = []

    class _Scm:
        async def list_issue_comments(self, *_a: object, **kwargs: Any) -> list[dict[str, Any]]:
            calls.append(kwargs)
            page = kwargs.get("params", {}).get("page", 1)
            if page != 1:
                return []
            return [
                {
                    "body": (
                        f"Evidence:\nhead_sha: {_HEAD}\n"
                        "video: https://example.com/comment-proof.mp4\n"
                    )
                }
            ]

    state = init_tool_state(owner="o", name="r", dir=str(tmp_path))
    tool_context = ToolContext(
        agent_id="claude",
        repo=RepoIdentity(owner="o", name="r"),
        payload=ResolvedPayload(event=PayloadEvent(trigger="pull_request", issue_number=7)),
        scm=cast("ScmProvider", _Scm()),
        modes=compute_modes("claude"),
        tool_state=state,
        mcp_server_url="",
        tmpdir=str(tmp_path),
        trust_tier="trusted",
    )

    async def _body(_ctx: object) -> str:
        return ""

    monkeypatch.setattr(
        "mergecraft.action.review_pull._pull_request_body",
        _body,
    )
    run = main_mod.RunContext(
        settings=RepoSettings.model_validate({"uiProof": {"enabled": True}}),
        tool_context=tool_context,
        tool_state=state,
        gh_event={"pull_request": {"number": 7}},
    )
    await record_ui_proof_comment_sources(run)
    assert calls
    assert "params" in calls[0]
    assert state.pull_request_comment_bodies
    assert "comment-proof.mp4" in state.pull_request_comment_bodies[0]


def test_ensure_ui_proof_evaluated_caches_on_tool_state(tmp_path: Path, monkeypatch) -> None:
    from mergecraft.mcp.context import PayloadEvent, RepoIdentity, ResolvedPayload, ToolContext
    from mergecraft.mcp.tool_state import init_tool_state, primary_repo_state
    from mergecraft.utils.github import GitHubClient

    monkeypatch.chdir(tmp_path)
    cfg = tmp_path / ".mergecraft"
    cfg.mkdir()
    (cfg / "config.yaml").write_text("uiProof:\n  enabled: true\n", encoding="utf-8")
    state = init_tool_state(owner="o", name="r", dir=str(tmp_path))
    primary_repo_state(state).checkout_sha = _HEAD
    primary_repo_state(state).full_changed_paths = ["src/App.tsx"]
    state.pull_request_body_cached = f"Evidence:\nhead_sha: {_HEAD}\nvideo: https://x.test/v.mp4\n"
    ctx = ToolContext(
        agent_id="claude",
        repo=RepoIdentity(owner="o", name="r"),
        payload=ResolvedPayload(event=PayloadEvent(trigger="pull_request", issue_number=1)),
        github=GitHubClient(token=""),
        tool_state=state,
    )
    rows = ensure_ui_proof_evaluated(ctx)
    assert rows == []
    assert state.ui_proof_evaluation is not None
    assert state.ui_proof_evaluation.status == "valid"
