"""Validate my-ci's decisions answer for the Needs a decision view (read-only)."""

from __future__ import annotations

import re
from typing import Any

_REPO = re.compile(r"^[^/\s]+/[^/\s]+$")
_KINDS = frozenset(
    {
        "blocking-findings",
        "past-fix-retry-cap",
        "stale-review",
        "inconclusive-run",
    }
)
_SEVERITIES = frozenset({"Critical", "Major", "Minor", "Trivial"})


class DecisionsRefused(Exception):
    """The decisions answer is not usable."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def parse_decisions_payload(body: Any) -> list[dict[str, Any]]:
    """Return normalized items from my-ci's decisions JSON."""
    if not isinstance(body, dict) or set(body) != {"items"}:
        raise DecisionsRefused("bad-answer", "my-ci's decisions answer has the wrong shape")
    raw = body["items"]
    if not isinstance(raw, list):
        raise DecisionsRefused("bad-answer", "my-ci's decisions answer is not a list")
    if len(raw) > 500:
        raise DecisionsRefused("bad-answer", "my-ci's decisions answer is too large")
    return [_parse_item(item, index) for index, item in enumerate(raw)]


def _parse_item(value: Any, index: int) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise DecisionsRefused("bad-answer", f"decisions item {index} is not an object")
    keys = {
        "repo",
        "number",
        "title",
        "url",
        "ageSeconds",
        "mergeBlocked",
        "highestSeverity",
        "kind",
        "summary",
    }
    if set(value) - keys:
        raise DecisionsRefused("bad-answer", f"decisions item {index} carries unknown fields")
    missing = keys - set(value)
    if missing:
        raise DecisionsRefused("bad-answer", f"decisions item {index} is missing fields")
    repo = value["repo"]
    if not isinstance(repo, str) or _REPO.fullmatch(repo) is None:
        raise DecisionsRefused("bad-answer", f"decisions item {index} has an invalid repo")
    number = value["number"]
    if not isinstance(number, int) or number < 1:
        raise DecisionsRefused("bad-answer", f"decisions item {index} has an invalid number")
    title = value["title"]
    if not isinstance(title, str) or not title or len(title) > 500:
        raise DecisionsRefused("bad-answer", f"decisions item {index} has an invalid title")
    url = value["url"]
    if not isinstance(url, str) or not url.startswith("https://") or len(url) > 2000:
        raise DecisionsRefused("bad-answer", f"decisions item {index} has an invalid url")
    age = value["ageSeconds"]
    if not isinstance(age, int) or age < 0:
        raise DecisionsRefused("bad-answer", f"decisions item {index} has invalid ageSeconds")
    merge_blocked = value["mergeBlocked"]
    if not isinstance(merge_blocked, bool):
        raise DecisionsRefused("bad-answer", f"decisions item {index} has invalid mergeBlocked")
    severity = value["highestSeverity"]
    if severity is not None and (
        not isinstance(severity, str) or severity not in _SEVERITIES
    ):
        raise DecisionsRefused("bad-answer", f"decisions item {index} has invalid highestSeverity")
    kind = value["kind"]
    if not isinstance(kind, str) or kind not in _KINDS:
        raise DecisionsRefused("bad-answer", f"decisions item {index} has invalid kind")
    summary = value["summary"]
    if not isinstance(summary, str) or not summary or len(summary) > 2000:
        raise DecisionsRefused("bad-answer", f"decisions item {index} has invalid summary")
    return {
        "repo": repo,
        "number": number,
        "title": title,
        "url": url,
        "ageSeconds": age,
        "mergeBlocked": merge_blocked,
        "highestSeverity": severity,
        "kind": kind,
        "summary": summary,
    }


__all__ = ["DecisionsRefused", "parse_decisions_payload"]
