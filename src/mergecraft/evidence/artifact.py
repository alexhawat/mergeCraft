"""Render and publish a review as a GitHub Pull Request Artifact (prototype).

GitHub pull request artifacts are in public preview (2026-12-15). An artifact is
a Markdown or raw HTML document attached to a pull request's **Artifacts** tab and
optionally pinned to a commit. This module turns one run's
:class:`~mergecraft.evidence.packet.MergeEvidencePacket` into a deterministic,
self-contained HTML report and publishes it, best effort, under the stable name
``mergecraft-review``.

The renderer is pure: it reads only the typed packet and never performs I/O. All
packet text is untrusted (PR titles, paths, finding prose, analyzer output, CI
messages) and is escaped; the document loads no scripts, styles, fonts or images
from anywhere.

The publisher runs only after a formal review verdict was published and its
receipt is bound to the reviewed commit. Every failure (disabled flag, missing
receipt, preview unavailable, HTTP 403/404/422/5xx, malformed response) resolves
to "skip the artifact" and never touches the review or its checks.
"""

from __future__ import annotations

import html
import re
from typing import TYPE_CHECKING, Any, Final, Literal

from loguru import logger

from mergecraft.findings.severity import SEVERITY_ORDER, normalize_severity

if TYPE_CHECKING:
    from mergecraft.analyzers.finding import Finding
    from mergecraft.config.settings import RepoSettings
    from mergecraft.evidence.packet import MergeEvidencePacket
    from mergecraft.mcp.context import ToolContext

REVIEW_ARTIFACT_NAME: Final = "mergecraft-review"
ARTIFACT_TYPE_EMBEDDED_HTML: Final = "embedded_html"

CalloutTier = Literal["success", "caution", "critical"]

_CALLOUT_LABELS: Final[dict[CalloutTier, str]] = {
    "success": "Passing",
    "caution": "Needs attention",
    "critical": "Blocking",
}
_FULL_OID_RE: Final = re.compile(r"^[0-9a-fA-F]{40}$")
_ENABLED_VALUES: Final[frozenset[str]] = frozenset({"enabled"})
_DISABLED_VALUES: Final[frozenset[str]] = frozenset({"disabled"})
_SEVERITY_ORDER: Final[tuple[str, ...]] = tuple(
    sorted(SEVERITY_ORDER, key=lambda name: -SEVERITY_ORDER[name])
)
_SKIP_MUTATION_STATUSES: Final[frozenset[int]] = frozenset({403, 404, 422})

_CSS: Final = """
:root{color-scheme:light dark;--bg:#f6f8fa;--surface:#ffffff;--surface-2:#f0f3f6;--ink:#1f2328;
--muted:#59636e;--line:#d0d7de;--accent:#0969da;--ok:#1a7f37;--ok-bg:#dafbe1;--warn:#9a6700;
--warn-bg:#fff8c5;--bad:#cf222e;--bad-bg:#ffebe9;--code:#eaeef2;--radius:10px;
--sans:-apple-system,BlinkMacSystemFont,"Segoe UI",Helvetica,Arial,sans-serif;
--mono:ui-monospace,SFMono-Regular,"SF Mono",Menlo,Consolas,"Liberation Mono",monospace}
@media (prefers-color-scheme:dark){:root{--bg:#0d1117;--surface:#161b22;--surface-2:#21262d;
--ink:#e6edf3;--muted:#9198a1;--line:#30363d;--accent:#4493f8;--ok:#3fb950;--ok-bg:#12261e;
--warn:#d29922;--warn-bg:#2e2411;--bad:#f85149;--bad-bg:#321a1a;--code:#262c36}}
*{box-sizing:border-box}
html{scroll-behavior:smooth}
body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.55 var(--sans);
overflow-wrap:anywhere}
main{max-width:1040px;margin:0 auto;padding:28px 18px 48px}
header.doc{border-bottom:1px solid var(--line);margin-bottom:22px;padding-bottom:16px}
.eyebrow{color:var(--muted);font-size:12px;font-weight:600;letter-spacing:.06em;
text-transform:uppercase;margin:0 0 6px}
h1{font-size:26px;line-height:1.25;margin:0 0 8px}
h2{font-size:19px;margin:0 0 12px}
h3{font-size:15px;margin:18px 0 8px}
h4{font-size:13px;margin:14px 0 6px;color:var(--muted);text-transform:uppercase;
letter-spacing:.04em}
p{margin:0 0 10px}
a{color:var(--accent)}
code,pre{font-family:var(--mono);font-size:12.5px}
code{background:var(--code);border-radius:4px;padding:1px 5px}
pre{background:var(--code);border:1px solid var(--line);border-radius:6px;margin:6px 0;
padding:10px;overflow:auto;white-space:pre-wrap;word-break:break-word}
pre code{background:none;padding:0}
nav.toc{display:flex;flex-wrap:wrap;gap:6px 12px;margin:14px 0 0;font-size:13px}
nav.toc a{text-decoration:none}
section.card{background:var(--surface);border:1px solid var(--line);border-radius:var(--radius);
margin:0 0 16px;padding:18px}
.callout{border-left:5px solid var(--line);border-radius:var(--radius);margin:0 0 16px;
padding:16px 18px;background:var(--surface)}
.callout--success{border-color:var(--ok);background:var(--ok-bg)}
.callout--caution{border-color:var(--warn);background:var(--warn-bg)}
.callout--critical{border-color:var(--bad);background:var(--bad-bg)}
.callout h2{margin:0 0 4px}
.callout .reason{font-weight:600;margin:0 0 8px}
.callout .facts{display:flex;flex-wrap:wrap;gap:6px 18px;font-size:13px;color:var(--muted)}
.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:10px;
margin:0 0 16px}
.stat{background:var(--surface);border:1px solid var(--line);border-radius:var(--radius);
padding:12px 14px}
.stat .num{display:block;font-size:24px;font-weight:700;line-height:1.2}
.stat .label{display:block;color:var(--muted);font-size:12px}
.table-wrap{overflow-x:auto}
table{width:100%;border-collapse:collapse;font-size:13px;margin:6px 0 12px}
th,td{border:1px solid var(--line);padding:6px 8px;text-align:left;vertical-align:top}
th{background:var(--surface-2);font-weight:600}
td code{white-space:nowrap}
.badge{display:inline-block;border:1px solid var(--line);border-radius:999px;font-size:11px;
font-weight:700;line-height:1.5;padding:1px 8px;text-transform:uppercase;letter-spacing:.03em}
.badge--Critical{background:var(--bad-bg);border-color:var(--bad);color:var(--bad)}
.badge--Major{background:var(--warn-bg);border-color:var(--warn);color:var(--warn)}
.badge--Minor{background:var(--surface-2);color:var(--ink)}
.badge--Trivial{background:var(--surface-2);color:var(--muted)}
.badge--ok{background:var(--ok-bg);border-color:var(--ok);color:var(--ok)}
.badge--bad{background:var(--bad-bg);border-color:var(--bad);color:var(--bad)}
.badge--muted{background:var(--surface-2);color:var(--muted)}
.finding{border:1px solid var(--line);border-radius:8px;margin:10px 0;padding:12px 14px;
background:var(--surface)}
.finding__head{display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin-bottom:6px}
.finding__head .anchor{margin-left:auto;text-decoration:none;font-weight:700}
.location{margin:0 0 6px;color:var(--muted)}
.message{white-space:pre-wrap;font-weight:600}
.meta{display:grid;grid-template-columns:max-content minmax(0,1fr);gap:2px 12px;margin:10px 0 0;
font-size:12.5px}
.meta dt{color:var(--muted)}
.meta dd{margin:0}
details{margin:8px 0}
summary{cursor:pointer;font-weight:600}
.ledger-counts{display:flex;flex-wrap:wrap;gap:6px 14px;font-size:13px;margin:4px 0 8px}
.gap-note{color:var(--muted);font-size:13px;border-top:1px dashed var(--line);margin-top:10px;
padding-top:8px}
.draft-notes{background:var(--warn-bg);border:1px solid var(--warn);border-radius:8px;
padding:12px 16px}
.draft-notes ul{margin:6px 0 0;padding-left:20px}
.steps{margin:0;padding-left:20px}
footer.doc{color:var(--muted);font-size:12px;border-top:1px solid var(--line);margin-top:22px;
padding-top:12px}
@media (max-width:640px){main{padding:18px 12px 36px}h1{font-size:21px}section.card{padding:14px}}
@media print{body{background:#fff}nav.toc{display:none}section.card,.finding{break-inside:avoid}}
""".strip()


def resolve_review_artifacts_enabled(*, action_input: str | None, repo_setting: bool) -> bool:
    """Resolve the opt-in artifact flag: unset input defers, present input wins.

    Mirrors ``resolve_sarif_upload_enabled``: an absent Action input defers to
    the repository's ``review.artifacts`` (default ``False``), a present
    ``enabled``/``disabled`` input decides in both directions, and anything else
    resolves to the restrictive outcome (off) with a warning.
    """
    value = (action_input or "").strip().lower()
    if not value:
        return repo_setting
    if value in _ENABLED_VALUES:
        return True
    if value in _DISABLED_VALUES:
        return False
    logger.warning(
        "unrecognised review_artifacts input {!r}; review artifacts stay off "
        "(valid values: disabled, enabled)",
        action_input,
    )
    return False


def artifact_commit_oid(packet: MergeEvidencePacket) -> str | None:
    """Return the reviewed head SHA when it is a full commit OID, else ``None``.

    Artifacts are pinned to the reviewed commit; a missing or abbreviated SHA
    cannot address a commit association, so it skips publication.
    """
    sha = packet.reviewed_head_sha
    if not isinstance(sha, str) or not _FULL_OID_RE.fullmatch(sha):
        return None
    return sha.lower()


def callout_tier(packet: MergeEvidencePacket) -> CalloutTier:
    """Derive the presentation callout tier from the packet's verdict signals.

    This is a visual summary only, never a gate: a failure or a recorded
    ``request_changes`` is blocking; a passing structural decision with no
    conflicting terminal verdict is passing; anything else needs attention.
    """
    verdict = packet.decision.verdict if packet.decision is not None else None
    terminal = packet.agent_terminal_verdict
    if verdict == "failure" or terminal == "request_changes":
        return "critical"
    if verdict == "success" and terminal in (None, "approve"):
        return "success"
    return "caution"


def _esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def _status_class(status: str) -> str:
    value = status.strip().lower()
    if value in {"pass", "passed", "success", "ok", "green"}:
        return "ok"
    if value in {"fail", "failed", "failure", "error", "red"}:
        return "bad"
    return "muted"


def _gate_label(passed: bool | None) -> tuple[str, str]:
    if passed is True:
        return "Passed", "ok"
    if passed is False:
        return "Failed", "bad"
    return "Not measured", "muted"


def _finding_location(finding: Finding) -> str:
    start = finding.start_line
    end = finding.end_line
    if start is None:
        return finding.path
    if end is not None and end != start:
        return f"{finding.path}:{start}-{end}"
    return f"{finding.path}:{start}"


def _ordered_findings(findings: list[Finding]) -> list[tuple[int, Finding]]:
    def key(finding: Finding) -> tuple[object, ...]:
        return (
            -SEVERITY_ORDER[normalize_severity(finding.severity)],
            finding.path,
            finding.start_line or 0,
            finding.end_line or 0,
            finding.rule_id,
            finding.tool,
            finding.fingerprint,
            finding.message,
        )

    return list(enumerate(sorted(findings, key=key), start=1))


def _render_meta(packet: MergeEvidencePacket, commit: str | None) -> str:
    commit_line = (
        f"<p>Reviewed commit <code>{_esc(commit)}</code></p>"
        if commit is not None
        else "<p>No full reviewed commit SHA was recorded in this packet.</p>"
    )
    return f"""<header class="doc">
<p class="eyebrow">mergeCraft review artifact · prototype · schema {_esc(packet.schema_version)}</p>
<h1>{_esc(packet.change_id)}</h1>
{commit_line}
<nav class="toc" aria-label="Sections">
<a href="#verdict">Verdict</a>
<a href="#checks">Pre-merge checks</a>
<a href="#findings">Findings</a>
<a href="#analyzers">Analyzer evidence</a>
<a href="#ci">CI evidence</a>
<a href="#coverage">Coverage</a>
<a href="#mutation">Mutation</a>
<a href="#details">Run details</a>
</nav>
</header>"""


def _render_verdict(packet: MergeEvidencePacket, commit: str | None) -> str:
    tier = callout_tier(packet)
    label = _CALLOUT_LABELS[tier]
    decision = packet.decision
    terminal = packet.agent_terminal_verdict
    terminal_label = "No terminal verdict"
    if terminal == "approve":
        terminal_label = "Approve"
    elif terminal == "request_changes":
        terminal_label = "Request changes"
    verdict = decision.verdict if decision is not None else "not recorded"
    reason = decision.reason if decision is not None else "No structural decision was recorded."
    action = decision.action if decision is not None else None
    mode = decision.mode if decision is not None else None
    facts = [
        f"Agent verdict: <strong>{_esc(terminal_label)}</strong>",
        f"Structural verdict: <strong>{_esc(verdict)}</strong>",
        f"Callout tier: <strong>{_esc(tier)}</strong> ({_esc(label)})",
    ]
    if action:
        facts.append(f"Gate action: <code>{_esc(action)}</code>")
    if mode:
        facts.append(f"Gate mode: <code>{_esc(mode)}</code>")
    if decision is not None and decision.decided_by:
        facts.append(f"Decided by: <code>{_esc(decision.decided_by)}</code>")
    if packet.triage is not None:
        triage_bits = [f"triage tier <code>{_esc(packet.triage.tier)}</code>"]
        if packet.triage.recognizer:
            triage_bits.append(f"recognizer <code>{_esc(packet.triage.recognizer)}</code>")
        facts.append("Run path: " + ", ".join(triage_bits))
    commit_fact = (
        f"<span>Commit <code>{_esc(commit[:12])}</code></span>"
        if commit is not None
        else "<span>Commit not recorded</span>"
    )
    return f"""<section class="callout callout--{tier}" id="verdict" data-tier="{tier}">
<h2>{_esc(label)}</h2>
<p class="reason">{_esc(reason)}</p>
<div class="facts">{"".join(f"<span>{fact}</span>" for fact in facts)}{commit_fact}</div>
</section>"""


def _render_stats(packet: MergeEvidencePacket, by_source: dict[str, int]) -> str:
    blocking = sum(
        1
        for finding in packet.findings
        if normalize_severity(finding.severity) in {"Critical", "Major"}
    )
    stats = [
        (str(len(packet.findings)), "Findings in packet"),
        (str(blocking), "Critical / Major"),
        (str(by_source.get("analyzer", 0)), "Analyzer findings"),
        (str(by_source.get("ci", 0)), "CI-sourced findings"),
        (str(by_source.get("agent", 0)), "Agent findings"),
        (str(len(packet.files_changed)), "Files changed"),
    ]
    cards = "".join(
        f'<div class="stat"><span class="num">{_esc(num)}</span>'
        f'<span class="label">{_esc(label)}</span></div>'
        for num, label in stats
    )
    return f'<div class="stats" aria-label="Review summary counts">{cards}</div>'


def _render_checks(packet: MergeEvidencePacket) -> str:
    parts = ['<section class="card" id="checks"><h2>Pre-merge checks</h2>']
    if packet.deterministic_checks:
        rows = "".join(
            "<tr>"
            f"<td>{_esc(check.name)}</td>"
            f'<td><span class="badge badge--{_status_class(check.status)}">'
            f"{_esc(check.status)}</span></td>"
            f"<td><code>{_esc(check.command)}</code></td>"
            "</tr>"
            for check in packet.deterministic_checks
        )
        parts.append(
            '<div class="table-wrap"><table><thead><tr>'
            "<th>Check</th><th>Status</th><th>Command</th></tr></thead>"
            f"<tbody>{rows}</tbody></table></div>"
        )
    else:
        parts.append("<p>No deterministic checks were recorded in the evidence packet.</p>")
    blast = packet.blast_radius
    if blast is not None:
        parts.append("<h3>Blast-radius classification</h3>")
        parts.append(
            '<div class="table-wrap"><table><tbody>'
            f"<tr><th>Lane</th><td>{_esc(blast.lane)}</td></tr>"
            f"<tr><th>Auto-merge lane</th><td>{_esc(blast.auto_merge_lane)}</td></tr>"
            f"<tr><th>Reason</th><td>{_esc(blast.reason)}</td></tr>"
            f"<tr><th>Next action</th><td>{_esc(blast.next_action)}</td></tr>"
            "</tbody></table></div>"
        )
        if blast.checklist:
            gate_rows = "".join(
                "<tr>"
                f"<td><code>{_esc(gate.gate)}</code></td>"
                f'<td><span class="badge badge--{_gate_label(gate.passed)[1]}">'
                f"{_esc(_gate_label(gate.passed)[0])}</span></td>"
                "</tr>"
                for gate in blast.checklist
            )
            parts.append(
                "<h3>Blast-radius checklist</h3>"
                '<div class="table-wrap"><table><thead><tr>'
                "<th>Gate</th><th>Result</th></tr></thead>"
                f"<tbody>{gate_rows}</tbody></table></div>"
            )
        if blast.reasons:
            reason_rows = "".join(
                "<tr>"
                f"<td><code>{_esc(reason.code)}</code></td>"
                f"<td>{_esc(reason.lane)}</td>"
                f"<td>{_esc(reason.message)}</td>"
                "</tr>"
                for reason in blast.reasons
            )
            parts.append(
                "<h3>Lane reasons</h3>"
                '<div class="table-wrap"><table><thead><tr>'
                "<th>Code</th><th>Lane</th><th>Message</th></tr></thead>"
                f"<tbody>{reason_rows}</tbody></table></div>"
            )
        if blast.categories:
            parts.append(
                "<p><strong>Categories:</strong> "
                + ", ".join(f"<code>{_esc(item)}</code>" for item in blast.categories)
                + "</p>"
            )
    parts.append("</section>")
    return "".join(parts)


def _render_finding(index: int, finding: Finding) -> str:
    severity = normalize_severity(finding.severity)
    slug = severity.lower()
    parts = [
        f'<article class="finding finding--{slug}" id="finding-{index}" '
        f'data-severity="{_esc(severity)}">',
        '<header class="finding__head">',
        f'<span class="badge badge--{_esc(severity)}">{_esc(severity)}</span>',
        f"<span><code>{_esc(finding.tool)}</code> · <code>{_esc(finding.rule_id)}</code></span>",
        f'<a class="anchor" href="#finding-{index}" aria-label="Permalink to this finding">#</a>',
        "</header>",
        f'<p class="location"><code>{_esc(_finding_location(finding))}</code></p>',
        f'<p class="message">{_esc(finding.message)}</p>',
    ]
    if finding.evidence:
        snippets = "".join(
            f"<pre><code>{_esc(snippet)}</code></pre>" for snippet in finding.evidence
        )
        parts.append(
            f'<details class="finding__evidence"><summary>Evidence '
            f"({len(finding.evidence)})</summary>{snippets}</details>"
        )
    if finding.remediation:
        parts.append(f"<p><strong>Remediation:</strong> {_esc(finding.remediation)}</p>")
    if finding.autofix:
        parts.append(
            f'<details class="finding__autofix"><summary>Suggested fix</summary>'
            f"<pre><code>{_esc(finding.autofix)}</code></pre></details>"
        )
    meta = [
        ("Category", finding.category),
        ("Confidence", finding.confidence),
        ("Source", finding.source),
        ("Introduced by PR", finding.introduced_by_pr),
        ("Scope", finding.scope),
        ("Fingerprint", finding.fingerprint),
    ]
    if finding.cluster_id:
        meta.append(("Cluster", finding.cluster_id))
    if finding.lens:
        meta.append(("Lens", finding.lens))
    if finding.collateral:
        meta.append(("Collateral paths", ", ".join(finding.collateral)))
    meta_html = "".join(f"<dt>{_esc(label)}</dt><dd>{_esc(value)}</dd>" for label, value in meta)
    parts.append(f'<dl class="meta">{meta_html}</dl>')
    parts.append("</article>")
    return "".join(parts)


def _render_findings(ordered: list[tuple[int, Finding]]) -> str:
    parts = ['<section class="card" id="findings"><h2>Findings by severity</h2>']
    if not ordered:
        parts.append("<p>No findings were recorded in the evidence packet.</p>")
        parts.append("</section>")
        return "".join(parts)
    grouped: dict[str, list[tuple[int, Finding]]] = {name: [] for name in _SEVERITY_ORDER}
    for index, finding in ordered:
        grouped[normalize_severity(finding.severity)].append((index, finding))
    counts = " · ".join(f"{_esc(name)}: {len(grouped[name])}" for name in _SEVERITY_ORDER)
    parts.append(f'<p class="ledger-counts">{counts}</p>')
    for name in _SEVERITY_ORDER:
        rows = grouped[name]
        if not rows:
            continue
        parts.append(
            f'<h3 id="severity-{name.lower()}" data-severity="{_esc(name)}">'
            f"{_esc(name)} ({len(rows)})</h3>"
        )
        parts.extend(_render_finding(index, finding) for index, finding in rows)
    parts.append("</section>")
    return "".join(parts)


def _render_draft_notes(packet: MergeEvidencePacket) -> str:
    if not packet.draft_notes:
        return ""
    items = "".join(f"<li>{_esc(note.message)}</li>" for note in packet.draft_notes)
    return f"""<section class="card" id="draft-notes">
<h2>Draft notes — review incomplete</h2>
<div class="draft-notes"><strong>This review ended without a result.</strong> What follows are
the reviewer's unfinalized drafted claims, kept for diagnosis only. They are not findings, carry
no severity or location, and the review must be run again.<ul>{items}</ul></div>
</section>"""


def _render_analyzer_findings(ordered: list[tuple[int, Finding]]) -> str:
    analyzer_rows = [(index, finding) for index, finding in ordered if finding.source == "analyzer"]
    if not analyzer_rows:
        return "<p>No analyzer-sourced findings were recorded in the evidence packet.</p>"
    rows = "".join(
        "<tr>"
        f'<td><a href="#finding-{index}">finding-{index}</a></td>'
        f"<td>{_esc(normalize_severity(finding.severity))}</td>"
        f"<td><code>{_esc(finding.tool)}</code> / <code>{_esc(finding.rule_id)}</code></td>"
        f"<td><code>{_esc(_finding_location(finding))}</code></td>"
        f"<td>{_esc(finding.category)}</td>"
        "</tr>"
        for index, finding in analyzer_rows
    )
    return (
        f"<p>{len(analyzer_rows)} analyzer-sourced finding(s), all rendered under "
        '<a href="#findings">Findings by severity</a>; each anchor opens the full '
        "message, evidence snippet and remediation.</p>"
        '<div class="table-wrap"><table><thead><tr>'
        "<th>Artifact anchor</th><th>Severity</th><th>Tool / rule</th>"
        "<th>Location</th><th>Category</th></tr></thead>"
        f"<tbody>{rows}</tbody></table></div>"
    )


def _render_analyzer_ledger(packet: MergeEvidencePacket) -> str:
    evidence = packet.analyzers
    if evidence is None:
        return "<p>No analyzer disposition ledger was recorded in this evidence packet.</p>"
    parts: list[str] = []
    if evidence.settings_resolved_from or evidence.settings_detail:
        parts.append(
            "<p><strong>Analyzer settings resolved from:</strong> "
            f"<code>{_esc(evidence.settings_resolved_from or 'unknown')}</code>"
            + (f" — {_esc(evidence.settings_detail)}" if evidence.settings_detail else "")
            + "</p>"
        )
    if not evidence.dispositions:
        parts.append("<p>No disposition sections were recorded.</p>")
    for section in evidence.dispositions:
        counts = section.counts
        parts.append(f"<h3>Disposition ledger: <code>{_esc(section.source)}</code></h3>")
        count_bits = [
            f"raw <strong>{counts.raw}</strong>",
            f"kept <strong>{counts.kept}</strong>",
            f"merged <strong>{counts.merged}</strong>",
            f"downgraded <strong>{counts.downgraded}</strong>",
        ]
        count_bits.extend(
            f"dropped by <code>{_esc(stage)}</code>: <strong>{number}</strong>"
            for stage, number in sorted(counts.dropped_by_stage.items())
        )
        parts.append(
            '<div class="ledger-counts">'
            + "".join(f"<span>{bit}</span>" for bit in count_bits)
            + "</div>"
        )
        if section.entries:
            entry_rows = "".join(
                "<tr>"
                f"<td><code>{_esc(entry.hit_id)}</code></td>"
                f"<td>{_esc(entry.disposition)}</td>"
                f"<td>{_esc(entry.stage)}</td>"
                f"<td>{_esc(entry.reason)}</td>"
                f"<td><code>{_esc(entry.ref or '')}</code></td>"
                "</tr>"
                for entry in section.entries
            )
            parts.append(
                '<div class="table-wrap"><table><thead><tr>'
                "<th>Hit</th><th>Disposition</th><th>Stage</th><th>Reason</th>"
                "<th>Ref</th></tr></thead>"
                f"<tbody>{entry_rows}</tbody></table></div>"
            )
        if section.suppression_audit:
            audit_rows = "".join(
                "<tr>"
                f"<td><code>{_esc(row.fingerprint)}</code></td>"
                f"<td>{_esc(row.decision)}</td>"
                f"<td>{_esc(row.reason)}</td>"
                "</tr>"
                for row in section.suppression_audit
            )
            parts.append(
                "<h4>Suppression audit</h4>"
                '<div class="table-wrap"><table><thead><tr>'
                "<th>Fingerprint</th><th>Decision</th><th>Reason</th></tr></thead>"
                f"<tbody>{audit_rows}</tbody></table></div>"
            )
        if section.orphaned_hit_ids:
            orphans = "".join(
                f"<li><code>{_esc(hit_id)}</code></li>" for hit_id in section.orphaned_hit_ids
            )
            parts.append(
                f"<p><strong>Open ledger — unaccounted raw hits:</strong></p><ul>{orphans}</ul>"
            )
    return "".join(parts)


def _render_analyzers(packet: MergeEvidencePacket, ordered: list[tuple[int, Finding]]) -> str:
    return (
        '<section class="card" id="analyzers"><h2>Analyzer evidence</h2>'
        + _render_analyzer_findings(ordered)
        + _render_analyzer_ledger(packet)
        + "</section>"
    )


def _render_ci(packet: MergeEvidencePacket, ordered: list[tuple[int, Finding]]) -> str:
    ci_rows = [(index, finding) for index, finding in ordered if finding.source == "ci"]
    if ci_rows:
        rows = "".join(
            "<tr>"
            f'<td><a href="#finding-{index}">finding-{index}</a></td>'
            f"<td>{_esc(normalize_severity(finding.severity))}</td>"
            f"<td><code>{_esc(finding.tool)}</code> / <code>{_esc(finding.rule_id)}</code></td>"
            f"<td><code>{_esc(_finding_location(finding))}</code></td>"
            f"<td>{_esc(finding.message)}</td>"
            "</tr>"
            for index, finding in ci_rows
        )
        table = (
            f"<p>{len(ci_rows)} CI-sourced finding(s) recorded in the packet.</p>"
            '<div class="table-wrap"><table><thead><tr>'
            "<th>Artifact anchor</th><th>Severity</th><th>Tool / rule</th>"
            "<th>Location</th><th>Message</th></tr></thead>"
            f"<tbody>{rows}</tbody></table></div>"
        )
    else:
        table = "<p>No CI-sourced findings were recorded in this evidence packet.</p>"
    return (
        '<section class="card" id="ci"><h2>CI evidence</h2>'
        + table
        + '<p class="gap-note">Not carried by the evidence packet schema in this prototype: '
        "CI check-run summaries and CI failure clusters. Only CI-sourced rows already present "
        "in <code>findings</code> can be shown. The review comment or workflow log remains the "
        "source for the rest.</p></section>"
    )


def _render_coverage(packet: MergeEvidencePacket) -> str:
    coverage = packet.coverage
    parts = ['<section class="card" id="coverage"><h2>Changed-line coverage</h2>']
    if coverage is None:
        parts.append(
            "<p>No changed-line coverage section was recorded in this evidence packet.</p>"
        )
        parts.append("</section>")
        return "".join(parts)
    added = (
        f"{coverage.added_lines_read} / {coverage.added_lines_total} added lines read"
        if coverage.added_lines_total is not None and coverage.added_lines_read is not None
        else "not observed"
    )
    pulls = ", ".join(f"#{number}" for number in coverage.credited_pulls)
    credited = (
        f"<tr><th>Credited from reviewed pull requests</th>"
        f"<td>{coverage.hunks_credited} ({_esc(pulls)})</td></tr>"
        if coverage.hunks_credited
        else ""
    )
    complete_label, complete_class = (
        ("Complete", "ok") if coverage.complete else ("Incomplete", "bad")
    )
    parts.append(
        '<div class="table-wrap"><table><tbody>'
        f"<tr><th>Hunk coverage</th><td>{coverage.hunks_covered} / {coverage.hunks_total}</td></tr>"
        f"{credited}"
        f"<tr><th>Line coverage</th><td>{coverage.lines_covered} / {coverage.lines_total}</td></tr>"
        f"<tr><th>Added lines read</th><td>{_esc(added)}</td></tr>"
        f'<tr><th>Delivery complete</th><td><span class="badge badge--{complete_class}">'
        f"{complete_label}</span></td></tr>"
        "</tbody></table></div>"
    )
    if coverage.uncovered:
        rows = "".join(
            "<tr>"
            f"<td><code>{_esc(row.path)}</code></td>"
            f"<td>{_esc(_range_label(row.start_line, row.end_line))}</td>"
            f"<td><code>{_esc(row.cause)}</code></td>"
            "</tr>"
            for row in coverage.uncovered
        )
        parts.append(
            "<h3>Uncovered ranges</h3>"
            '<div class="table-wrap"><table><thead><tr>'
            "<th>Path</th><th>Lines</th><th>Cause</th></tr></thead>"
            f"<tbody>{rows}</tbody></table></div>"
        )
    parts.append("</section>")
    return "".join(parts)


def _range_label(start_line: int, end_line: int) -> str:
    if start_line <= 0 or end_line <= 0:
        return "unknown range"
    if start_line == end_line:
        return str(start_line)
    return f"{start_line}-{end_line}"


def _render_details(packet: MergeEvidencePacket) -> str:
    agent = packet.agent
    meta = [
        ("Change", packet.change_id),
        ("Schema version", packet.schema_version),
        ("Agent", agent.id),
        ("Agent version", agent.version),
        ("Model", agent.model),
        ("Requested model", agent.requested_model or "(not recorded)"),
        ("Executed model", agent.executed_model or "(not recorded)"),
        ("Provider", agent.provider or "(not recorded)"),
        ("Fallback index", str(agent.fallback_index)),
        ("Fallback occurred", "yes" if agent.fallback_occurred else "no"),
    ]
    if agent.dispatched_lens_ids:
        meta.append(("Dispatched lenses", ", ".join(agent.dispatched_lens_ids)))
    if packet.run_id:
        meta.append(("Run id", packet.run_id))
    if packet.triage is not None:
        meta.append(("Triage tier", packet.triage.tier))
        if packet.triage.recognizer:
            meta.append(("Triage recognizer", packet.triage.recognizer))
        meta.append(("Triage reason", packet.triage.reason))
    rows = "".join(f"<dt>{_esc(label)}</dt><dd>{_esc(value)}</dd>" for label, value in meta)
    parts = [
        '<section class="card" id="details"><h2>Run details</h2>',
        f'<dl class="meta">{rows}</dl>',
    ]
    if packet.files_changed:
        files = "".join(f"<li><code>{_esc(path)}</code></li>" for path in packet.files_changed)
        parts.append(
            f'<details class="files-changed"><summary>Files changed '
            f"({len(packet.files_changed)})</summary><ul>{files}</ul></details>"
        )
    else:
        parts.append("<p>No changed files were recorded in the evidence packet.</p>")
    parts.append("</section>")
    return "".join(parts)


def _render_mutation() -> str:
    return (
        '<section class="card" id="mutation"><h2>Mutation evidence</h2>'
        "<p>No mutation evidence is carried by the evidence packet schema in this prototype. "
        "Mutation testing results, if configured, remain in the run's workflow artifacts.</p>"
        "</section>"
    )


def render_review_artifact(packet: MergeEvidencePacket) -> str:
    """Render one deterministic, self-contained HTML review artifact.

    Pure function of ``packet``: no timestamps, randomness, environment reads or
    network I/O. All untrusted text is HTML-escaped; the document contains inline
    CSS only (no scripts, external styles, fonts, images or URLs).
    """
    commit = artifact_commit_oid(packet)
    ordered = _ordered_findings(packet.findings)
    by_source: dict[str, int] = {}
    for _, finding in ordered:
        by_source[finding.source] = by_source.get(finding.source, 0) + 1
    body = "".join(
        [
            _render_meta(packet, commit),
            _render_verdict(packet, commit),
            _render_stats(packet, by_source),
            _render_checks(packet),
            _render_findings(ordered),
            _render_draft_notes(packet),
            _render_analyzers(packet, ordered),
            _render_ci(packet, ordered),
            _render_coverage(packet),
            _render_mutation(),
            _render_details(packet),
            '<footer class="doc">Generated deterministically from mergeCraft\'s Merge '
            "Evidence Packet by the pull request artifacts prototype. No external scripts, "
            "styles or network requests are loaded. GitHub pull request artifacts are in "
            "public preview and their contents may be incomplete; verify before relying "
            "on them.</footer>",
        ]
    )
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        '<meta name="referrer" content="no-referrer">\n'
        f"<title>mergeCraft review — {_esc(packet.change_id)}</title>\n"
        f"<style>\n{_CSS}\n</style>\n</head>\n<body>\n<main>\n{body}\n</main>\n</body>\n</html>\n"
    )


def _http_status(exc: BaseException) -> int | None:
    response: Any = getattr(exc, "response", None)
    status: Any = getattr(response, "status_code", None)
    return status if isinstance(status, int) and not isinstance(status, bool) else None


def _artifact_gate(
    packet: MergeEvidencePacket, ctx: ToolContext
) -> tuple[str | None, int | None, str | None]:
    """Return ``(commit_oid, pull_number, skip_reason)`` for this run."""
    state = ctx.tool_state
    if state.terminal_publication_failed:
        return (None, None, "the run's review publication failed")
    if state.terminal_publication_mismatch:
        return (None, None, "the published review verdict does not match the recorded verdict")
    if state.review_publication_sticky_only:
        return (None, None, "the run recorded a sticky comment only, not a formal review")
    commit = artifact_commit_oid(packet)
    if commit is None:
        return (None, None, "the evidence packet has no full reviewed commit SHA")
    review = state.review
    if review is None or review.verdict not in {"approve", "request_changes"}:
        return (None, None, "no formal review verdict receipt was published")
    if not review.reviewed_sha or review.reviewed_sha.lower() != commit:
        return (None, None, "the published review receipt is not bound to the reviewed commit")
    pull_number: Any = state.pr_number
    if pull_number is None and ctx.payload.event.issue_number is not None:
        pull_number = ctx.payload.event.issue_number
    if not isinstance(pull_number, int) or isinstance(pull_number, bool) or pull_number <= 0:
        return (None, None, "the run has no pull request number")
    return (commit, pull_number, None)


async def publish_review_artifact(
    ctx: ToolContext,
    packet: MergeEvidencePacket,
    *,
    settings: RepoSettings,
    action_input: str | None = None,
) -> bool:
    """Publish ``packet`` as the ``mergecraft-review`` HTML artifact, best effort.

    Returns ``True`` only when GitHub accepted the ``PUT``. The flag is checked
    first, so a run that did not opt in makes no request. Every other outcome —
    including a declined preview (403/404/422), a 5xx, a missing receipt or a
    render error — logs and returns ``False``; this function never raises into
    the review pipeline and never changes the review or its checks.
    """
    if not resolve_review_artifacts_enabled(
        action_input=action_input, repo_setting=settings.review.artifacts
    ):
        return False
    try:
        commit, pull_number, skip_reason = _artifact_gate(packet, ctx)
        if skip_reason is not None or commit is None or pull_number is None:
            logger.debug("review artifact: skipped — {}", skip_reason)
            return False
        from mergecraft.scm.github import github_client_from_scm

        client = github_client_from_scm(ctx.scm)
        if client is None:
            logger.debug("review artifact: skipped — the configured SCM is not GitHub")
            return False
        body = render_review_artifact(packet)
        result = await client.put_pull_artifact(
            ctx.repo.owner,
            ctx.repo.name,
            pull_number,
            REVIEW_ARTIFACT_NAME,
            body=body,
            artifact_type=ARTIFACT_TYPE_EMBEDDED_HTML,
            commit_oid=commit,
        )
        number = result.get("number")
        logger.info(
            "review artifact: published '{}' for PR #{} at {} (artifact number={})",
            REVIEW_ARTIFACT_NAME,
            pull_number,
            commit[:12],
            number if isinstance(number, int) else "unknown",
        )
        return True
    except Exception as exc:  # artifact publication must never fail the review
        status = _http_status(exc)
        if status in _SKIP_MUTATION_STATUSES or (status is not None and status >= 500):
            logger.warning(
                "review artifact: GitHub returned HTTP {}; skipping the artifact for PR #{} "
                "— the review and its checks are unchanged",
                status,
                ctx.tool_state.pr_number,
            )
        else:
            logger.warning(
                "review artifact: skipped ({}: {}) — the review and its checks are unchanged",
                type(exc).__name__,
                exc,
            )
        return False


__all__ = [
    "ARTIFACT_TYPE_EMBEDDED_HTML",
    "REVIEW_ARTIFACT_NAME",
    "CalloutTier",
    "artifact_commit_oid",
    "callout_tier",
    "publish_review_artifact",
    "render_review_artifact",
    "resolve_review_artifacts_enabled",
]
