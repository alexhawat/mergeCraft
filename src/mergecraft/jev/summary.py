"""Render the Jev summary section for a review body (#786).

Jev's questions and answers were computed, logged, and discarded — this module
is the only place that turns them into the section a human reads. It is a
pure leaf: no I/O, no client, no settings resolution. Callers pass in exactly
what happened (enabled, a skip reason, or predictions) and get back Markdown
or ``None``.

Two properties are load-bearing and covered by tests, not just docstrings:

* With Jev disabled, this returns ``None`` — the caller must not render an
  empty section or a "disabled" line, so the review body stays byte-identical
  to a run with no Jev at all.
* Every rendered section states that Jev is advisory and names its pinned
  model, so a confident-looking confidence score is never mistaken for a
  verdict (`predict_jev_action` returns ``enforced=False`` unconditionally —
  see ``docs/jev-gate-patterns.md``'s enforcement-status section).

Exports:
    JEV_SKIP_REASON_LABELS: Human labels for the ``JevSkipReason`` tokens.
    render_jev_review_section: Build the collapsed Markdown section, or None.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Sequence

JEV_SKIP_REASON_LABELS: dict[str, str] = {
    "disabled": "Jev was enabled but a required pack was disabled",
    "credential_absent": "the `TYPESAFE_API_KEY` credential was not available",
    "kill_switch": "the token budget kill switch was active",
    "no_diff": "no diff was materialized for this run, so there was nothing to screen",
}

_ADVISORY_NOTE = (
    "Advisory only. Jev ranks and annotates candidate units; it never skips the "
    "reviewer, suppresses a finding, or blocks a merge — `enforced` is always "
    "`false`. Thresholds are unmeasured starting points, not calibrated values "
    "(see `docs/jev-gate-patterns.md`)."
)

_JUDGE_ADVISORY_NOTE = (
    "Advisory only. The Jev judge runs *beside* the LLM verifier, never instead "
    'of it: every attestation is `scope="run"` and non-blocking, and a '
    "judge-vs-verifier disagreement is a signal, not a gate (D6/J4.5)."
)


def _prediction_row(prediction: Mapping[str, Any]) -> str:
    unit_id = str(prediction.get("unit_id") or "unknown-unit")
    lane = prediction.get("lane") or "—"
    choice = prediction.get("choice") or "—"
    severity = prediction.get("severity") or "—"
    confidence = prediction.get("confidence")
    confidence_display = f"{confidence:.2f}" if isinstance(confidence, (int, float)) else "—"
    return f"| `{unit_id}` | {lane} | {choice} | {severity} | {confidence_display:>10} |"


def render_jev_review_section(
    *,
    enabled: bool,
    skip_reason: str | None,
    predictions: Sequence[Mapping[str, Any]] | None,
    model: str,
    dispatch_skips: Sequence[str] | None = None,
) -> str | None:
    """Render the collapsed Jev summary section, or ``None`` when it must be absent.

    Args:
        enabled: ``settings.jev.enabled`` for this run. ``False`` always
            returns ``None`` — no empty section, no "disabled" line (#786).
        skip_reason: ``OfflineReviewResult.jev_skip_reason`` — one of
            ``disabled`` / ``credential_absent`` / ``kill_switch`` when Jev
            was enabled but did not run, else ``None``.
        predictions: Per-unit ``JevPrediction`` dumps from
            ``dispatch_residual_units``, when Jev ran to completion.
        model: The pinned Jev model id, for the section footer.
        dispatch_skips: Skip codes for units Jev did not screen at dispatch
            time — a kill switch, an absent credential discovered mid-run, or
            a transport error. These produce no prediction, so without them an
            all-skipped run is indistinguishable from a clean screen (#786).

    Returns:
        str | None: Markdown ``<details>`` block, or ``None`` when Jev is
        disabled for this run.
    """
    if not enabled:
        return None

    if skip_reason:
        label = JEV_SKIP_REASON_LABELS.get(skip_reason, skip_reason)
        lines = [
            "<details>",
            "<summary>Jev screening — enabled, did not run</summary>",
            "",
            f"Jev is enabled but this run recorded a skip: `{skip_reason}` — {label}.",
            "",
            _ADVISORY_NOTE,
            "",
            "</details>",
        ]
        return "\n".join(lines)

    rows = list(predictions or [])
    skips = list(dispatch_skips or [])
    flagged = [row for row in rows if str(row.get("choice", "")).lower() not in {"", "clean"}]
    if skips and not rows:
        # Every unit skipped. Reporting "0 units, 0 flagged" here would be a
        # clean screen that never happened.
        summary = f"Jev screening — did not screen ({len(skips)} units skipped)"
    elif skips:
        summary = (
            f"Jev screening — {len(rows)} units, {len(flagged)} flagged, "
            f"{len(skips)} skipped (shadow, advisory)"
        )
    else:
        summary = f"Jev screening — {len(rows)} units, {len(flagged)} flagged (shadow, advisory)"

    lines = ["<details>", f"<summary>{summary}</summary>", ""]
    if rows:
        lines.extend(
            [
                "| Unit | Lane | Choice | Severity | Confidence |",
                "|------|------|--------|----------|-----------:|",
            ]
        )
        lines.extend(_prediction_row(row) for row in rows)
        lines.append("")
    elif not skips:
        lines.append("_No residual units were screened this run._")
        lines.append("")
    if skips:
        counts = Counter(skips)
        lines.append(
            f"**{len(skips)} unit(s) were not screened.** This is not a clean result — "
            "Jev never assessed them."
        )
        lines.append("")
        for code, count in sorted(counts.items()):
            label = JEV_SKIP_REASON_LABELS.get(code, code)
            lines.append(f"- `{code}` x{count} — {label}")
        lines.append("")
    lines.append(f"Model `{model}`.")
    lines.append("")
    lines.append(_ADVISORY_NOTE)
    lines.append("")
    lines.append("</details>")
    return "\n".join(lines)


def _prob(value: Any) -> str:
    return f"{value:.2f}" if isinstance(value, (int, float)) else "—"


def _evidence_row(index: int, row: Mapping[str, Any]) -> str:
    if row.get("skipped"):
        reason = str(row.get("reason") or "unknown")
        return f"| evidence #{index} | skipped (`{reason}`) | — | — |"
    relation = str(row.get("relation") or "—")
    return (
        f"| evidence #{index} | {relation} | {_prob(row.get('falsifiable'))} "
        f"| {_prob(row.get('located'))} |"
    )


def render_jev_judge_section(judge: Mapping[str, Any] | None) -> str | None:
    """Render the parallel Jev judge battery as an advisory Markdown section.

    Pure leaf: the input is a ``ParallelJudgeResult`` dump. ``None`` in means
    ``None`` out — the judge did not run, so no section renders. Attestations
    are listed by rule id and message; they are ``scope="run"`` signals and
    the section says so.
    """
    if not judge:
        return None
    evidence = [row for row in judge.get("evidence") or [] if isinstance(row, Mapping)]
    claims = judge.get("claims")
    claims_map: Mapping[str, Any] = claims if isinstance(claims, Mapping) else {}
    attestations = [row for row in judge.get("findings") or [] if isinstance(row, Mapping)]

    lines = [
        "<details>",
        f"<summary>Jev judge — {len(evidence)} evidence check(s), "
        f"{len(attestations)} attestation(s) (shadow, advisory)</summary>",
        "",
    ]
    if evidence:
        lines.extend(
            [
                "| Check | Relation to cited code | Falsifiable | Located |",
                "|-------|------------------------|------------:|--------:|",
            ]
        )
        lines.extend(_evidence_row(index + 1, row) for index, row in enumerate(evidence))
        lines.append("")
    if claims_map:
        if claims_map.get("skipped"):
            reason = str(claims_map.get("reason") or "unknown")
            lines.append(f"Prose-claim battery skipped (`{reason}`).")
        else:
            lines.append(
                "Prose-claim battery: backed-by-row "
                f"{_prob(claims_map.get('backed_by_row'))}, blocking-language "
                f"{_prob(claims_map.get('blocking_language'))}, contradicts-verdict "
                f"{_prob(claims_map.get('contradicts_verdict'))}."
            )
        lines.append("")
    if attestations:
        lines.append("**Attestations (non-blocking):**")
        lines.append("")
        for row in attestations:
            rule_id = str(row.get("rule_id") or "jev")
            message = str(row.get("message") or "").replace("\n", " ").strip()
            lines.append(f"- `{rule_id}` — {message}")
        lines.append("")
    pin = judge.get("pin")
    pin_map: Mapping[str, Any] = pin if isinstance(pin, Mapping) else {}
    model = str(pin_map.get("model") or "")
    if model:
        lines.append(f"Model `{model}`.")
        lines.append("")
    lines.append(_JUDGE_ADVISORY_NOTE)
    lines.append("")
    lines.append("</details>")
    return "\n".join(lines)


__all__ = [
    "JEV_SKIP_REASON_LABELS",
    "render_jev_judge_section",
    "render_jev_review_section",
]
