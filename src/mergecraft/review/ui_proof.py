"""Deterministic UI visual-proof gate for pull requests.

When ``uiProof.enabled`` is true and the diff touches configured UI globs,
mergeCraft scans the pull request description and issue comments for an
``Evidence`` block whose ``head_sha`` matches the reviewed head commit and
that carries at least one screenshot or video link. Missing proof yields a
finding; stale SHA yields a separate finding; valid proof is linked from the
published review summary.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Literal

from mergecraft.analyzers.finding import Finding, make_finding
from mergecraft.classify.path_globs import path_full_matches_glob

if TYPE_CHECKING:
    from collections.abc import Sequence

    from mergecraft.config.settings import UiProofSettings

UiProofStatus = Literal["disabled", "exempt", "not_applicable", "valid", "stale", "missing"]

UI_PROOF_TOOL: Final[str] = "ui-proof"
RULE_MISSING: Final[str] = "ui-proof-missing"
RULE_STALE: Final[str] = "ui-proof-stale"

_CATEGORY: Final[str] = "Stability & Availability"

_DEFAULT_UI_PATH_GLOBS: Final[tuple[str, ...]] = (
    "**/*.tsx",
    "**/*.jsx",
    "**/*.vue",
    "**/*.css",
    "**/*.scss",
    "**/templates/**",
    "**/static/**",
    "**/public/**",
    "**/ui/**",
    "**/components/**",
)

_FULL_SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}", re.IGNORECASE)
_EVIDENCE_HEADING = re.compile(r"^evidence\s*:?\s*$", re.IGNORECASE)
_KV_LINE = re.compile(r"^([a-zA-Z][a-zA-Z0-9_-]*)\s*:\s*(.+)$")
_HTTP_URL = re.compile(r"^https?://\S+", re.IGNORECASE)
_MARKDOWN_IMAGE = re.compile(r"!\[[^\]]*\]\(\s*(https?://[^)\s]+)\s*\)", re.IGNORECASE)
_MARKDOWN_VIDEO_LINK = re.compile(
    r"\[[^\]]*\]\(\s*(https?://[^)\s]+\.(?:mp4|webm|mov|gif)(?:[?#][^)\s]*)?)\s*\)",
    re.IGNORECASE,
)
_INLINE_IMAGE_URL = re.compile(
    r"(?:<img\b[^>]*\bsrc=[\"'](https?://[^\"']+)[\"']|"
    r"(https?://user-images\.githubusercontent\.com/\S+)|"
    r"(https?://github\.com/[^/\s]+/[^/\s]+/assets/\S+))",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class ParsedEvidenceBlock:
    """One ``Evidence`` section parsed from markdown prose."""

    head_sha: str | None
    videos: tuple[str, ...]
    screenshots: tuple[str, ...]
    steps: str | None
    manifest_hash: str | None
    has_visual: bool


@dataclass(frozen=True, slots=True)
class UiProofEvaluation:
    """Result of evaluating UI proof for one run."""

    status: UiProofStatus
    ui_paths: tuple[str, ...]
    proof: ParsedEvidenceBlock | None
    stale_sha: str | None
    primary_media_url: str | None
    head_sha: str | None
    gate_findings: tuple[Finding, ...] = ()


def _normalize_repo_path(path: str) -> str:
    normalized = path.replace("\\", "/")
    if normalized.startswith("./"):
        normalized = normalized.removeprefix("./")
    return normalized


def _resolved_ui_globs(settings: UiProofSettings) -> tuple[str, ...]:
    declared = tuple(g.strip() for g in settings.paths if g.strip())
    if declared:
        return declared
    return _DEFAULT_UI_PATH_GLOBS


def _full_sha(value: str) -> str | None:
    lowered = value.strip().lower()
    return lowered if _FULL_SHA.fullmatch(lowered) else None


def sha_matches_stored(*, stored: str, head_sha: str) -> bool:
    """Whether *stored* is a full-length hex SHA equal to *head_sha* (case-insensitive)."""
    left, right = _full_sha(stored), _full_sha(head_sha)
    return left is not None and right is not None and left == right


def ui_paths_in_change(
    changed_paths: Sequence[str],
    settings: UiProofSettings,
) -> tuple[str, ...]:
    """Return sorted UI paths from *changed_paths* that match configured globs."""
    globs = _resolved_ui_globs(settings)
    matched: list[str] = []
    for raw in changed_paths:
        path = _normalize_repo_path(raw)
        if any(path_full_matches_glob(glob, path) for glob in globs):
            matched.append(path)
    return tuple(dict.fromkeys(matched))


def _is_http_url(value: str) -> bool:
    text = value.strip()
    if not _HTTP_URL.match(text):
        return False
    return not any(ch in text for ch in " \t\n\r<>\"')")


def _collect_visual_urls(key: str, value: str, videos: list[str], screenshots: list[str]) -> None:
    lowered = key.casefold()
    text = value.strip()
    if not text or not _is_http_url(text):
        return
    if lowered in {"video", "recording"}:
        videos.append(text)
        return
    if lowered in {"screenshot", "image"}:
        screenshots.append(text)
        return


def _block_has_visual(body: str, block: ParsedEvidenceBlock) -> bool:
    if block.videos or block.screenshots:
        return True
    if _MARKDOWN_IMAGE.search(body):
        return True
    if _MARKDOWN_VIDEO_LINK.search(body):
        return True
    return bool(_INLINE_IMAGE_URL.search(body))


def parse_evidence_blocks(text: str) -> list[tuple[ParsedEvidenceBlock, str]]:
    """Parse every ``Evidence`` block from *text*; returns ``(block, section_body)`` pairs."""
    if not text or not text.strip():
        return []
    lines = text.splitlines()
    results: list[tuple[ParsedEvidenceBlock, str]] = []
    index = 0
    while index < len(lines):
        if not _EVIDENCE_HEADING.match(lines[index].strip()):
            index += 1
            continue
        start = index
        index += 1
        section_lines: list[str] = []
        videos: list[str] = []
        screenshots: list[str] = []
        head_sha: str | None = None
        steps: str | None = None
        manifest_hash: str | None = None
        while index < len(lines):
            line = lines[index]
            stripped = line.strip()
            if not stripped:
                index += 1
                break
            if stripped.startswith("#") and section_lines:
                break
            if _EVIDENCE_HEADING.match(stripped) and section_lines:
                break
            section_lines.append(line)
            kv = _KV_LINE.match(stripped)
            if kv:
                key, value = kv.group(1), kv.group(2)
                if key.casefold() == "head_sha":
                    head_sha = value.strip()
                elif key.casefold() == "steps":
                    steps = value.strip()
                elif key.casefold() == "manifest_hash":
                    manifest_hash = value.strip()
                else:
                    _collect_visual_urls(key, value, videos, screenshots)
            index += 1
        body = "\n".join(lines[start:index])
        block = ParsedEvidenceBlock(
            head_sha=head_sha,
            videos=tuple(videos),
            screenshots=tuple(screenshots),
            steps=steps,
            manifest_hash=manifest_hash,
            has_visual=False,
        )
        has_visual = _block_has_visual(body, block)
        block = ParsedEvidenceBlock(
            head_sha=block.head_sha,
            videos=block.videos,
            screenshots=block.screenshots,
            steps=block.steps,
            manifest_hash=block.manifest_hash,
            has_visual=has_visual,
        )
        if has_visual or block.head_sha:
            results.append((block, body))
    return results


def _pick_primary_media(block: ParsedEvidenceBlock) -> str | None:
    if block.videos:
        return block.videos[0]
    if block.screenshots:
        return block.screenshots[0]
    return None


def _label_exempt(labels: Sequence[str], exempt: Sequence[str]) -> bool:
    if not exempt:
        return False
    lowered = {label.strip().casefold() for label in labels if label.strip()}
    return any(name.strip().casefold() in lowered for name in exempt if name.strip())


def evaluate_ui_proof(
    *,
    settings: UiProofSettings,
    changed_paths: Sequence[str],
    head_sha: str,
    pr_body: str | None,
    comment_bodies: Sequence[str],
    labels: Sequence[str],
) -> UiProofEvaluation:
    """Pure evaluation: no I/O."""
    if not settings.enabled:
        return UiProofEvaluation(
            status="disabled",
            ui_paths=(),
            proof=None,
            stale_sha=None,
            primary_media_url=None,
            head_sha=head_sha or None,
        )
    if _label_exempt(labels, settings.exempt_labels):
        return UiProofEvaluation(
            status="exempt",
            ui_paths=(),
            proof=None,
            stale_sha=None,
            primary_media_url=None,
            head_sha=head_sha or None,
        )
    ui_paths = ui_paths_in_change(changed_paths, settings)
    if not ui_paths:
        return UiProofEvaluation(
            status="not_applicable",
            ui_paths=(),
            proof=None,
            stale_sha=None,
            primary_media_url=None,
            head_sha=head_sha or None,
        )
    chunks: list[str] = []
    if pr_body and pr_body.strip():
        chunks.append(pr_body)
    chunks.extend(body for body in comment_bodies if body and body.strip())
    combined = "\n".join(chunks)
    blocks = [block for block, _ in parse_evidence_blocks(combined) if block.has_visual]
    matching = [
        block
        for block in blocks
        if block.head_sha and sha_matches_stored(stored=block.head_sha, head_sha=head_sha)
    ]
    if matching:
        proof = matching[0]
        return UiProofEvaluation(
            status="valid",
            ui_paths=ui_paths,
            proof=proof,
            stale_sha=None,
            primary_media_url=_pick_primary_media(proof),
            head_sha=head_sha or None,
        )
    stale_candidates = [block for block in blocks if block.head_sha]
    if stale_candidates:
        stale_sha = stale_candidates[0].head_sha
        return UiProofEvaluation(
            status="stale",
            ui_paths=ui_paths,
            proof=stale_candidates[0],
            stale_sha=stale_sha,
            primary_media_url=_pick_primary_media(stale_candidates[0]),
            head_sha=head_sha or None,
        )
    return UiProofEvaluation(
        status="missing",
        ui_paths=ui_paths,
        proof=None,
        stale_sha=None,
        primary_media_url=None,
        head_sha=head_sha or None,
    )


def _severity_for(settings: UiProofSettings) -> str:
    return "Major" if settings.severity == "blocking" else "Minor"


def _paths_snippet(paths: Sequence[str]) -> str:
    shown = list(paths[:3])
    hidden = len(paths) - len(shown)
    tail = f" (+{hidden} more)" if hidden > 0 else ""
    return ", ".join(f"`{path}`" for path in shown) + tail


def ui_proof_finding(
    evaluation: UiProofEvaluation,
    *,
    settings: UiProofSettings,
) -> Finding | None:
    """Return the gate finding for *evaluation*, if any."""
    severity = _severity_for(settings)
    paths_evidence = [f"ui_paths={path}" for path in evaluation.ui_paths[:8]]
    if evaluation.status == "missing":
        return make_finding(
            tool=UI_PROOF_TOOL,
            rule_id=RULE_MISSING,
            category=_CATEGORY,
            severity=severity,
            confidence="certain",
            message=(
                "User-facing UI files changed but no visual proof was found for the current "
                f"head commit (touched {_paths_snippet(evaluation.ui_paths)}). Add an "
                "`Evidence:` block with `head_sha`, and a `video:` or `screenshot:` link in "
                "the pull request description or a comment."
            ),
            path=evaluation.ui_paths[0] if evaluation.ui_paths else "",
            start_line=1,
            end_line=1,
            source="ci",
            scope="change",
            evidence=[*paths_evidence, f"head_sha={evaluation.head_sha or ''}"],
            remediation="Post visual proof using the documented `Evidence` block format.",
            introduced_by_pr="true",
        )
    if evaluation.status == "stale":
        return make_finding(
            tool=UI_PROOF_TOOL,
            rule_id=RULE_STALE,
            category=_CATEGORY,
            severity=severity,
            confidence="certain",
            message=(
                "Visual proof exists but its `head_sha` does not match the current pull request "
                f"head ({evaluation.head_sha or 'unknown'}); stale proof was "
                f"`{evaluation.stale_sha or 'unknown'}` (UI files: "
                f"{_paths_snippet(evaluation.ui_paths)})."
            ),
            path=evaluation.ui_paths[0] if evaluation.ui_paths else "",
            start_line=1,
            end_line=1,
            source="ci",
            scope="change",
            evidence=[
                *paths_evidence,
                f"head_sha={evaluation.head_sha or ''}",
                f"proof_head_sha={evaluation.stale_sha or ''}",
            ],
            remediation="Update the `Evidence` block so `head_sha` matches the latest commit.",
            introduced_by_pr="true",
        )
    return None


def ui_proof_findings_for_run(
    evaluation: UiProofEvaluation | None,
    *,
    settings: UiProofSettings | None,
) -> list[Finding]:
    """Findings to merge into the gate population."""
    if evaluation is None or settings is None or not settings.enabled:
        return []
    finding = ui_proof_finding(evaluation, settings=settings)
    return [finding] if finding is not None else []


def ui_proof_evidence_summary_line(evaluation: UiProofEvaluation | None) -> str | None:
    """One-line summary for the published review when proof matched."""
    if evaluation is None or evaluation.status != "valid":
        return None
    url = evaluation.primary_media_url
    if not url:
        return None
    head = evaluation.head_sha or evaluation.proof.head_sha if evaluation.proof else ""
    return f"- **Evidence:** [visual proof]({url}) (head_sha `{head}` matches)"


__all__ = [
    "RULE_MISSING",
    "RULE_STALE",
    "UI_PROOF_TOOL",
    "ParsedEvidenceBlock",
    "UiProofEvaluation",
    "UiProofStatus",
    "evaluate_ui_proof",
    "parse_evidence_blocks",
    "sha_matches_stored",
    "ui_paths_in_change",
    "ui_proof_evidence_summary_line",
    "ui_proof_finding",
    "ui_proof_findings_for_run",
]
