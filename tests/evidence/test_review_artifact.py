"""The pull request review artifact renders safely and publishes best effort."""

from __future__ import annotations

import html as html_mod
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Literal

import httpx
import pytest

from mergecraft.analyzers.dispositions import (
    DispositionCounts,
    DispositionEntry,
    SuppressionAuditRow,
)
from mergecraft.analyzers.finding import Finding, make_finding
from mergecraft.classify.blast_radius import BlastRadiusClassification, ChecklistGate, LaneReason
from mergecraft.config.settings import RepoSettings, apply_trust_tier_to_repo_settings
from mergecraft.evidence.artifact import (
    ARTIFACT_TYPE_EMBEDDED_HTML,
    REVIEW_ARTIFACT_NAME,
    artifact_commit_oid,
    callout_tier,
    publish_review_artifact,
    render_review_artifact,
    resolve_review_artifacts_enabled,
)
from mergecraft.evidence.build import build_packet
from mergecraft.evidence.packet import (
    AnalyzersEvidence,
    CoverageSection,
    Decision,
    DispositionSection,
    MergeEvidencePacket,
    TriageSection,
    UncoveredRange,
)
from mergecraft.mcp.tool_state import ReviewRecord
from tests.support.publication import RecordingReviewGitHub, publication_ctx

_FULL_SHA = "0123456789abcdef0123456789abcdef01234567"
_OTHER_SHA = "fedcba9876543210fedcba9876543210fedcba98"


def _finding(
    *,
    tool: str = "ruff",
    rule_id: str = "E501",
    category: str = "Maintainability & Code Quality",
    severity: str = "Major",
    confidence: str = "likely",
    message: str = "line too long",
    path: str = "src/app.py",
    start_line: int | None = 12,
    end_line: int | None = 14,
    source: Literal["analyzer", "agent", "ci"] = "analyzer",
    evidence: list[str] | None = None,
    remediation: str | None = "Wrap the line.",
    autofix: str | None = None,
    introduced_by_pr: Literal["true", "false", "unknown"] = "true",
    cluster_id: str | None = None,
    lens: str | None = None,
    collateral: list[str] | None = None,
) -> Finding:
    return make_finding(
        tool=tool,
        rule_id=rule_id,
        category=category,
        severity=severity,
        confidence=confidence,
        message=message,
        path=path,
        start_line=start_line,
        end_line=end_line,
        source=source,
        introduced_by_pr=introduced_by_pr,
        evidence=evidence,
        remediation=remediation,
        autofix=autofix,
        cluster_id=cluster_id,
        lens=lens,
        collateral=collateral,
    )


def _basic_packet(
    *, verdict: Literal["success", "failure", "neutral"] = "failure"
) -> MergeEvidencePacket:
    findings = [
        _finding(
            severity="Minor",
            path="src/util.py",
            start_line=5,
            end_line=5,
            message="unused helper",
            rule_id="F401",
            evidence=["def unused(): pass"],
        ),
        _finding(
            severity="Critical",
            path="src/app.py",
            start_line=12,
            end_line=14,
            message="command injection",
            rule_id="S603",
            evidence=["subprocess.run(user_input, shell=True)"],
            remediation="Pass an argv list and drop shell=True.",
            autofix="subprocess.run(['ls'], shell=False)",
            cluster_id="cluster-auth",
            lens="security",
            collateral=["src/other.py"],
        ),
        _finding(
            severity="Major",
            path="ci/build.log",
            start_line=1,
            end_line=1,
            message="CI failure: test job exited 1",
            source="ci",
            tool="github-actions",
            rule_id="ci:test",
            evidence=["FAILED tests/test_app.py::test_ok"],
            remediation=None,
        ),
        _finding(
            severity="Minor",
            path="src/agent.py",
            start_line=9,
            end_line=9,
            message="reviewer prose claim",
            source="agent",
            tool="agent",
            rule_id="agent:claim",
            remediation=None,
        ),
    ]
    blast = BlastRadiusClassification(
        lane="high",
        auto_merge_lane="forbidden",
        reason="Touches auth code.",
        next_action="Require human review.",
        categories=["Security & Privacy"],
        reasons=[LaneReason(code="auth_change", lane="high", message="Auth handler changed.")],
        checklist=[
            ChecklistGate(gate="focused_tests", passed=True),
            ChecklistGate(gate="rollback_plan", passed=False),
            ChecklistGate(gate="migration_safety", passed=None),
        ],
    )
    coverage = CoverageSection(
        hunks_total=4,
        hunks_covered=3,
        lines_total=100,
        lines_covered=80,
        added_lines_total=40,
        added_lines_read=35,
        complete=False,
        uncovered=[
            UncoveredRange(path="src/unknown.py", start_line=5, end_line=8, cause="not_delivered"),
            UncoveredRange(
                path="src/truncated.py", start_line=0, end_line=0, cause="no_inline_patch"
            ),
        ],
    )
    analyzers = AnalyzersEvidence(
        settings_resolved_from="base_snapshot",
        settings_detail="Read from the base branch.",
        dispositions=[
            DispositionSection(
                source="catalog",
                counts=DispositionCounts(
                    raw=3, kept=1, merged=1, downgraded=0, dropped_by_stage={"baseline": 1}
                ),
                entries=[
                    DispositionEntry(
                        hit_id="h-dropped",
                        disposition="dropped:baseline",
                        stage="baseline",
                        reason="Pre-existing on the base branch.",
                        ref="fp-base",
                    ),
                    DispositionEntry(
                        hit_id="h-kept",
                        disposition="kept",
                        stage="merge",
                        reason="Introduced by this pull request.",
                    ),
                ],
                suppression_audit=[
                    SuppressionAuditRow(
                        fingerprint="fp-base",
                        decision="suppressed",
                        reason="Matched the baseline suppressions.",
                    )
                ],
                orphaned_hit_ids=["h-orphan"],
            )
        ],
    )
    packet = build_packet(
        change_id="acme/demo#7",
        agent_id="claude",
        agent_version="1.2.3",
        model="claude-sonnet-4-5",
        provider="anthropic",
        files_changed=["src/app.py", "src/util.py"],
        findings=findings,
        deterministic_checks=[
            {"name": "lint", "status": "fail", "command": "ruff check src"},
            {"name": "unit-tests", "status": "pass", "command": "pytest -q"},
        ],
        blast_radius=blast,
        coverage=coverage,
        triage=TriageSection(tier="full", recognizer=None, reason="Not a trivial diff."),
        analyzers=analyzers,
        agent_terminal_verdict="request_changes",
        run_metrics=None,
    )
    return packet.model_copy(
        update={
            "decision": Decision(
                verdict=verdict,
                reason="A Critical finding blocks approval.",
                decided_by="mergecraft.agents.gates.decide_approval",
                action="block",
                mode="enforce",
            ),
            "reviewed_head_sha": _FULL_SHA,
        }
    )


class _TagAudit(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tags: list[str] = []
        self.attrs: list[tuple[str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append(tag)
        self.attrs.extend((tag, name) for name, _value in attrs)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append(tag)
        self.attrs.extend((tag, name) for name, _value in attrs)


_ALLOWED_TAGS = frozenset(
    {
        "html",
        "head",
        "meta",
        "title",
        "style",
        "body",
        "main",
        "header",
        "nav",
        "a",
        "section",
        "div",
        "span",
        "strong",
        "p",
        "h1",
        "h2",
        "h3",
        "h4",
        "article",
        "dl",
        "dt",
        "dd",
        "code",
        "pre",
        "details",
        "summary",
        "ul",
        "li",
        "table",
        "thead",
        "tbody",
        "tr",
        "th",
        "td",
        "footer",
    }
)
_ALLOWED_ATTRS = frozenset(
    {
        "lang",
        "charset",
        "name",
        "content",
        "class",
        "id",
        "href",
        "data-tier",
        "data-severity",
        "aria-label",
        "title",
    }
)


def test_render_is_deterministic_and_fully_self_contained() -> None:
    packet = _basic_packet()

    first = render_review_artifact(packet)
    second = render_review_artifact(packet)

    assert first == second
    assert first.startswith("<!DOCTYPE html>")
    assert first.count("<style>") == 1
    assert first.count("</style>") == 1
    lowered = first.lower()
    assert "<script" not in lowered
    assert "<link" not in lowered
    assert "<img" not in lowered
    assert "<iframe" not in lowered
    assert "src=" not in lowered
    assert "url(" not in lowered
    assert "@import" not in lowered
    assert "http://" not in lowered
    assert "https://" not in lowered


def test_render_contains_verdict_checks_counts_grouped_findings_and_long_tail() -> None:
    document = render_review_artifact(_basic_packet())

    assert "acme/demo#7" in document
    assert _FULL_SHA in document
    assert "Agent verdict: <strong>Request changes</strong>" in document
    assert "Structural verdict: <strong>failure</strong>" in document
    assert "Callout tier: <strong>critical</strong>" in document
    assert "Blocking" in document
    assert "ruff check src" in document
    assert "pytest -q" in document
    # Findings are grouped in fixed severity order and every finding is anchored.
    headings = ["severity-critical", "severity-major", "severity-minor", "severity-trivial"]
    positions = [document.index(f'id="{heading}"') for heading in headings[:3]]
    assert positions == sorted(positions)
    assert 'id="severity-trivial"' not in document
    checked_indices = list(range(1, 5))
    assert checked_indices
    assert all(f'id="finding-{index}"' in document for index in checked_indices)
    assert "src/app.py:12-14" in document
    assert "command injection" in document
    assert "subprocess.run(user_input, shell=True)" in document
    assert "Suggested fix" in document
    assert "cluster-auth" in document
    assert "src/other.py" in document
    # Analyzer overflow and its disposition ledger are present.
    assert "h-dropped" in document
    assert "Pre-existing on the base branch." in document
    assert "Matched the baseline suppressions." in document
    assert "h-orphan" in document
    assert "dropped by <code>baseline</code>: <strong>1</strong>" in document
    # CI rows present; missing clusters and mutation evidence are named as gaps.
    assert "CI failure: test job exited 1" in document
    assert "Not carried by the evidence packet schema" in document
    assert "CI failure clusters" in document
    assert "No mutation evidence is carried" in document
    # Coverage section renders the counts and uncovered ranges.
    assert "3 / 4" in document
    assert "80 / 100" in document
    assert "35 / 40 added lines read" in document
    assert "src/unknown.py" in document
    assert "5-8" in document
    assert "unknown range" in document
    assert "not_delivered" in document
    # Blast-radius checklist keeps measured and unmeasured gates distinct.
    assert "focused_tests" in document
    assert "rollback_plan" in document
    assert "migration_safety" in document
    assert "Not measured" in document
    # Summary counts: 2 analyzer, 1 CI, 1 agent finding.
    assert '<span class="num">4</span><span class="label">Findings in packet</span>' in document
    assert '<span class="num">2</span><span class="label">Analyzer findings</span>' in document
    assert '<span class="num">1</span><span class="label">CI-sourced findings</span>' in document
    assert '<span class="num">1</span><span class="label">Agent findings</span>' in document


@pytest.mark.parametrize(
    ("verdict", "terminal", "expected"),
    [
        ("success", "approve", "success"),
        ("success", None, "success"),
        ("failure", "request_changes", "critical"),
        ("failure", "approve", "critical"),
        ("neutral", "approve", "caution"),
        ("success", "request_changes", "critical"),
        ("neutral", None, "caution"),
    ],
)
def test_callout_tier_is_presentation_only(
    verdict: Literal["success", "failure", "neutral"],
    terminal: Literal["approve", "request_changes"] | None,
    expected: str,
) -> None:
    packet = _basic_packet(verdict=verdict).model_copy(update={"agent_terminal_verdict": terminal})
    assert callout_tier(packet) == expected
    assert f'data-tier="{expected}"' in render_review_artifact(packet)


def test_hostile_packet_text_is_escaped_in_every_surface() -> None:
    xss_tags = '"><script>alert("xss-tag-marker")</script>'
    xss_img = '\'><img src=x onerror=alert("xss-img-marker")>'
    xss_style = '</style><script>alert("xss-style-marker")</script>'
    xss_attr = '" onmouseover="alert(1)" data-x="'
    payloads = [xss_tags, xss_img, xss_style, xss_attr]

    findings = [
        _finding(
            tool=xss_tags,
            rule_id=xss_attr,
            message=xss_tags,
            path=f"src/{xss_img}/app.py",
            evidence=[xss_style, xss_img],
            remediation=xss_tags,
            autofix=xss_style,
            collateral=[xss_img],
            cluster_id=xss_attr,
            lens=xss_tags,
        ),
        _finding(
            severity="Minor",
            source="ci",
            message=xss_img,
            path=xss_style,
            evidence=[xss_tags],
            remediation=xss_style,
        ),
    ]
    blast = BlastRadiusClassification(
        lane="medium",
        auto_merge_lane="assisted",
        reason=xss_tags,
        next_action=xss_img,
        categories=[xss_style, xss_attr],
        reasons=[LaneReason(code=xss_attr, lane="medium", message=xss_tags)],
        checklist=[ChecklistGate(gate=xss_img, passed=False)],
    )
    coverage = CoverageSection(
        hunks_total=2,
        hunks_covered=1,
        lines_total=10,
        lines_covered=5,
        complete=False,
        uncovered=[UncoveredRange(path=xss_img, start_line=1, end_line=2, cause="not_delivered")],
    )
    analyzers = AnalyzersEvidence(
        settings_resolved_from="custom",
        settings_detail=xss_tags,
        dispositions=[
            DispositionSection(
                source="catalog",
                counts=DispositionCounts(raw=1, kept=0, dropped_by_stage={xss_attr: 1}),
                entries=[
                    DispositionEntry(
                        hit_id=xss_tags,
                        disposition="dropped:baseline",
                        stage=xss_attr,
                        reason=xss_style,
                        ref=xss_img,
                    )
                ],
                suppression_audit=[
                    SuppressionAuditRow(fingerprint=xss_tags, decision="reported", reason=xss_img)
                ],
                orphaned_hit_ids=[xss_img],
            )
        ],
    )
    packet = build_packet(
        change_id=f"acme/demo#7 {xss_tags}",
        agent_id=xss_attr,
        agent_version=xss_tags,
        model=xss_img,
        provider=xss_style,
        files_changed=[xss_img],
        findings=findings,
        deterministic_checks=[{"name": xss_tags, "status": xss_attr, "command": xss_img}],
        blast_radius=blast,
        coverage=coverage,
        triage=TriageSection(tier="full", reason=xss_tags),
        analyzers=analyzers,
        agent_terminal_verdict="request_changes",
    ).model_copy(
        update={
            "decision": Decision(
                verdict="failure", reason=xss_style, decided_by=xss_attr, action="block"
            ),
            "reviewed_head_sha": _FULL_SHA,
        }
    )

    document = render_review_artifact(packet)

    lowered = document.lower()
    forbidden_tags = ("<script", "<img", "<svg", "<iframe", "<object", "<embed", "<link")
    assert not [tag for tag in forbidden_tags if tag in lowered]
    assert document.count("</style>") == 1

    audit = _TagAudit()
    audit.feed(document)
    assert set(audit.tags) <= _ALLOWED_TAGS, set(audit.tags) - _ALLOWED_TAGS
    bad_attrs = [
        (tag, attr)
        for tag, attr in audit.attrs
        if attr not in _ALLOWED_ATTRS or attr.lower().startswith("on")
    ]
    assert not bad_attrs, bad_attrs

    assert not [payload for payload in payloads if payload in document]
    missing_escaped = [
        payload for payload in payloads if html_mod.escape(payload, quote=True) not in document
    ]
    assert not missing_escaped, missing_escaped


def test_draft_notes_are_warned_about_and_never_rendered_as_findings() -> None:
    draft = _finding(
        severity="Critical",
        path="draft/secret-location.py",
        start_line=99,
        end_line=99,
        message='unfinalized claim <script>alert("draft")</script>',
        remediation="Do not show this remediation.",
    )
    packet = _basic_packet().model_copy(update={"draft_notes": [draft]})

    document = render_review_artifact(packet)

    assert "Draft notes — review incomplete" in document
    assert "This review ended without a result." in document
    assert "draft/secret-location.py" not in document
    assert "Do not show this remediation." not in document
    assert "&lt;script&gt;alert(&quot;draft&quot;)&lt;/script&gt;" in document
    assert "<script" not in document.lower()
    # The draft note is not counted as a packet finding.
    assert '<span class="num">4</span><span class="label">Findings in packet</span>' in document


def test_empty_packet_renders_gracefully() -> None:
    packet = build_packet(
        change_id="acme/demo#8",
        agent_id="claude",
        agent_version="1.2.3",
        model="claude-sonnet-4-5",
        files_changed=[],
        findings=[],
        deterministic_checks=[],
    ).model_copy(
        update={
            "decision": Decision(verdict="neutral", reason="no evidence", decided_by="gates"),
            "reviewed_head_sha": None,
        }
    )

    document = render_review_artifact(packet)

    assert "No findings were recorded in the evidence packet." in document
    assert "No deterministic checks were recorded in the evidence packet." in document
    assert "No changed-line coverage section was recorded" in document
    assert "No analyzer-sourced findings were recorded" in document
    assert "No CI-sourced findings were recorded" in document
    assert "No full reviewed commit SHA was recorded" in document
    assert "Needs attention" in document


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (_FULL_SHA, _FULL_SHA),
        (_FULL_SHA.upper(), _FULL_SHA),
        ("abc123", None),
        (None, None),
        ("g" * 40, None),
        (_FULL_SHA + "a", None),
    ],
)
def test_artifact_commit_oid_requires_a_full_hex_sha(raw: str | None, expected: str | None) -> None:
    packet = _basic_packet().model_copy(update={"reviewed_head_sha": raw})
    assert artifact_commit_oid(packet) == expected


@pytest.mark.parametrize(
    ("action_input", "repo_setting", "expected"),
    [
        (None, False, False),
        (None, True, True),
        ("", True, True),
        ("enabled", False, True),
        ("ENABLED", False, True),
        ("disabled", True, False),
        (" disabled ", True, False),
        ("true", True, False),
        ("maybe", True, False),
    ],
)
def test_resolve_review_artifacts_enabled(
    action_input: str | None, repo_setting: bool, expected: bool
) -> None:
    assert (
        resolve_review_artifacts_enabled(action_input=action_input, repo_setting=repo_setting)
        is expected
    )


def test_untrusted_tier_drops_repo_artifact_opt_in() -> None:
    raw = RepoSettings.model_validate({"review": {"artifacts": True}})
    filtered, drops = apply_trust_tier_to_repo_settings(raw, "untrusted", source_label="fork PR")
    assert filtered.review.artifacts is False
    assert "review.artifacts" in drops
    assert raw.review.artifacts is True


class _ArtifactGitHub(RecordingReviewGitHub):
    def __init__(self, *, error: Exception | None = None) -> None:
        super().__init__()
        self.artifact_calls: list[dict[str, Any]] = []
        self.error = error

    async def put_pull_artifact(
        self,
        owner: str,
        repo: str,
        pull_number: int,
        name: str,
        *,
        body: str,
        artifact_type: str = "generic",
        commit_oid: str | None = None,
    ) -> dict[str, Any]:
        self.artifact_calls.append(
            {
                "owner": owner,
                "repo": repo,
                "pull_number": pull_number,
                "name": name,
                "body": body,
                "artifact_type": artifact_type,
                "commit_oid": commit_oid,
            }
        )
        if self.error is not None:
            raise self.error
        return {"id": 11, "number": 3, "name": name, "type": artifact_type}


def _published_ctx(
    tmp_path: Path,
    github: _ArtifactGitHub,
    *,
    verdict: str = "request_changes",
    reviewed_sha: str | None = _FULL_SHA,
) -> Any:
    ctx = publication_ctx(tmp_path, github=github, trust_tier="trusted")
    ctx.tool_state.review = ReviewRecord(
        id=99,
        node_id="PRR_99",
        reviewed_sha=reviewed_sha,
        verdict=verdict,
    )
    return ctx


def _enabled_settings(**review: Any) -> RepoSettings:
    return RepoSettings.model_validate({"review": {"artifacts": True, **review}})


@pytest.mark.asyncio
async def test_publish_sends_embedded_html_artifact_pinned_to_reviewed_commit(
    tmp_path: Path,
) -> None:
    github = _ArtifactGitHub()
    ctx = _published_ctx(tmp_path, github)
    packet = _basic_packet()

    published = await publish_review_artifact(ctx, packet, settings=_enabled_settings())

    assert published is True
    assert github.artifact_calls == [
        {
            "owner": "acme",
            "repo": "demo",
            "pull_number": 7,
            "name": REVIEW_ARTIFACT_NAME,
            "body": render_review_artifact(packet),
            "artifact_type": ARTIFACT_TYPE_EMBEDDED_HTML,
            "commit_oid": _FULL_SHA,
        }
    ]


@pytest.mark.asyncio
async def test_publish_is_off_by_default_and_action_input_overrides_both_ways(
    tmp_path: Path,
) -> None:
    github = _ArtifactGitHub()
    ctx = _published_ctx(tmp_path, github)
    packet = _basic_packet()

    assert await publish_review_artifact(ctx, packet, settings=RepoSettings()) is False
    assert github.artifact_calls == []

    assert (
        await publish_review_artifact(
            ctx, packet, settings=_enabled_settings(), action_input="disabled"
        )
        is False
    )
    assert github.artifact_calls == []

    assert (
        await publish_review_artifact(ctx, packet, settings=RepoSettings(), action_input="enabled")
        is True
    )
    assert len(github.artifact_calls) == 1

    assert (
        await publish_review_artifact(
            ctx, packet, settings=_enabled_settings(), action_input="bogus"
        )
        is False
    )
    assert len(github.artifact_calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "receipt",
    [
        None,
        ReviewRecord(id=99, node_id="n", reviewed_sha=_FULL_SHA, verdict=None),
        ReviewRecord(id=99, node_id="n", reviewed_sha=None, verdict="approve"),
        ReviewRecord(id=99, node_id="n", reviewed_sha=_OTHER_SHA, verdict="approve"),
    ],
    ids=["no-review", "diagnostic-only", "unbound-receipt", "different-commit"],
)
async def test_publish_skips_without_a_formal_review_receipt_for_the_reviewed_commit(
    tmp_path: Path, receipt: ReviewRecord | None
) -> None:
    github = _ArtifactGitHub()
    ctx = publication_ctx(tmp_path, github=github, trust_tier="trusted")
    ctx.tool_state.review = receipt

    assert (
        await publish_review_artifact(ctx, _basic_packet(), settings=_enabled_settings()) is False
    )
    assert github.artifact_calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "flag",
    ["terminal_publication_failed", "terminal_publication_mismatch", "sticky"],
)
async def test_publish_skips_when_publication_was_not_a_bound_formal_review(
    tmp_path: Path, flag: str
) -> None:
    github = _ArtifactGitHub()
    ctx = _published_ctx(tmp_path, github)
    if flag == "sticky":
        ctx.tool_state.review_publication_sticky_only = True
    else:
        setattr(ctx.tool_state, flag, True)

    assert (
        await publish_review_artifact(ctx, _basic_packet(), settings=_enabled_settings()) is False
    )
    assert github.artifact_calls == []


@pytest.mark.asyncio
async def test_publish_skips_without_a_full_reviewed_sha_in_the_packet(tmp_path: Path) -> None:
    github = _ArtifactGitHub()
    ctx = _published_ctx(tmp_path, github)
    packet = _basic_packet().model_copy(update={"reviewed_head_sha": "abc123"})

    assert await publish_review_artifact(ctx, packet, settings=_enabled_settings()) is False
    assert github.artifact_calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [403, 404, 422, 500, 429])
async def test_publish_degrades_gracefully_on_http_failures(tmp_path: Path, status: int) -> None:
    request = httpx.Request("PUT", "https://api.github.com/repos/acme/demo/pulls/7/artifacts/x")
    response = httpx.Response(status, request=request, json={"message": "no"})
    error = httpx.HTTPStatusError("refused", request=request, response=response)
    github = _ArtifactGitHub(error=error)
    ctx = _published_ctx(tmp_path, github)

    assert (
        await publish_review_artifact(ctx, _basic_packet(), settings=_enabled_settings()) is False
    )
    assert len(github.artifact_calls) == 1


@pytest.mark.asyncio
async def test_publish_degrades_gracefully_on_unexpected_and_render_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    github = _ArtifactGitHub(error=RuntimeError("network broke"))
    ctx = _published_ctx(tmp_path, github)
    assert (
        await publish_review_artifact(ctx, _basic_packet(), settings=_enabled_settings()) is False
    )
    assert len(github.artifact_calls) == 1

    from mergecraft.evidence import artifact as artifact_mod

    def _boom(_packet: Any) -> str:
        raise ValueError("cannot render")

    monkeypatch.setattr(artifact_mod, "render_review_artifact", _boom)
    assert (
        await publish_review_artifact(ctx, _basic_packet(), settings=_enabled_settings()) is False
    )
    assert len(github.artifact_calls) == 1
