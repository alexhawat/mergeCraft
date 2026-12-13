"""Advisory sections: LLM judge verdicts and Jev shadow render in the review record."""

from __future__ import annotations

from mergecraft.evidence.build import build_packet
from mergecraft.findings.ledger import render_deterministic_review_block
from tests.review_record.conftest import make_scoped_finding


def _packet():
    return build_packet(
        change_id="acme/demo#700",
        agent_id="claude",
        agent_version="0.0.1",
        model="claude-sonnet-4-5",
        files_changed=["src/app.py"],
        findings=[make_scoped_finding(scope="change", severity="Minor")],
        deterministic_checks=[],
    )


def _verdict_row(**overrides):
    row = {
        "fingerprint": "abc123def456",
        "verdict": "confirm",
        "reason": "Deterministic evidence supports the finding.",
        "pin": {
            "provider": "anthropic",
            "model": "claude-sonnet",
            "model_pinned": True,
            "judge_version": "v1",
            "rubric_version": "v1",
        },
        "deterministic_checks": ["ruff", "mypy"],
        "new_severity": None,
        "lane": "change",
        "publishable": True,
        "escalated_to_human": False,
        "recorded_withdrawn": False,
    }
    row.update(overrides)
    return row


def test_review_block_renders_judge_verdicts_section() -> None:
    block = render_deterministic_review_block(
        packet=_packet(),
        trust_tier="trusted",
        judge_verdicts=[_verdict_row()],
    )
    assert "LLM judge verdicts" in block
    assert "advisory" in block
    assert "anthropic/claude-sonnet" in block
    assert "confirm x1" in block


def test_review_block_renders_jev_advisory_section() -> None:
    jev_advisory = "### Jev screening (shadow, advisory)\n\nVerdict: clean."
    block = render_deterministic_review_block(
        packet=_packet(),
        trust_tier="trusted",
        jev_advisory=jev_advisory,
    )
    assert "### Jev screening (shadow, advisory)" in block
    assert "Verdict: clean." in block


def test_review_block_renders_both_advisory_sections() -> None:
    jev_advisory = "### Jev judge (shadow, advisory)\n\nEvidence table."
    block = render_deterministic_review_block(
        packet=_packet(),
        trust_tier="trusted",
        judge_verdicts=[_verdict_row(verdict="withdraw", recorded_withdrawn=True)],
        jev_advisory=jev_advisory,
    )
    assert "LLM judge verdicts" in block
    assert "withdraw x1" in block
    assert "### Jev judge (shadow, advisory)" in block
    assert block.index("LLM judge verdicts") < block.index("### Jev judge")


def test_review_block_without_advisories_stays_unchanged() -> None:
    baseline = render_deterministic_review_block(packet=_packet(), trust_tier="trusted")
    assert "LLM judge verdicts" not in baseline
    assert "Jev" not in baseline
    explicit_none = render_deterministic_review_block(
        packet=_packet(),
        trust_tier="trusted",
        judge_verdicts=None,
        jev_advisory=None,
    )
    assert explicit_none == baseline
    blank_jev = render_deterministic_review_block(
        packet=_packet(),
        trust_tier="trusted",
        judge_verdicts=[],
        jev_advisory="   ",
    )
    assert blank_jev == baseline
