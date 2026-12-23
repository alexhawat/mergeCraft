"""One source for the GitHub error bodies the publication tests answer with.

Two kinds are the **recorded** answers under ``tests/fixtures/recorded``
(``provenance`` names the capture); every other body is **hand-written** to
mirror the shapes GitHub's documentation describes, because no capture covers
it yet. Tests reach both through the same functions.

Kinds
-----
``review_422_unanchorable_strings`` (recorded: ``review_422_unanchorable``)
    A review refused because an inline comment's line cannot be placed on the
    diff: ``errors`` is a list of strings (``"Line could not be resolved"``),
    with no comment index. A review that mixes an anchorable and an
    unanchorable comment is refused with the same body
    (``review_422_mixed``, recorded: ``review_422_mixed``).
``review_422_commit_not_in_pr`` (recorded: ``review_422_commit_not_in_pr``)
    A review whose ``commit_id`` is not a commit of the pull request: neither
    an anchor problem nor an event refusal. (A ``commit_id`` of an *earlier*
    commit of the pull request is accepted: ``review_stale_commit`` is a 200.)
``review_422_own_pr_approve`` (recorded: ``review_422_approve_own_pr``)
    A 422 on the review event because the account that opened the pull
    request may not approve it; ``errors`` is a list of strings.
``review_422_own_pr_request_changes``
    The same refusal for REQUEST_CHANGES. Hand-written: not captured.
``review_422_comments_object_index`` / ``review_422_comments_object_no_index``
    An object form naming the failing comment (``field: comments``, with or
    without ``index``). Hand-written; no capture shows it: both recorded
    anchor refusals use the string form. Kept for the defensive branch of
    ``parse_comment_422_index``.
``review_422_thread_object_no_index``
    An object-form 422 on the review thread anchor
    (``field: pull_request_review_thread.line``) with no comment index.
    Hand-written; not captured (reproduction p2 case S6 and GitHub's REST
    documentation for create-a-review).
``review_422_approve_rejected``
    An object-form 422 on the ``event`` field. Hand-written; the recorded
    APPROVE refusal is ``review_422_own_pr_approve``'s string form.
``review_422_no_errors``
    A 422 with a message and no ``errors`` list. Hand-written.
``secondary_rate_limit_403`` / ``rate_limit_429``
    Rate-limit refusals, with ``retry-after: 1`` so a test can assert the wait.
    Hand-written: not captured.
``primary_rate_limit_403``
    A primary rate-limit refusal (``x-ratelimit-remaining: 0``) carrying the
    recorded ``review_created`` capture's rate-limit headers. Hand-written
    body and documented limit: a primary limit is never provoked.
``permission_403`` / ``server_error_502``
    A permission refusal and a transient server error. Hand-written: not
    captured.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any, Final

import httpx

from tests.support.recorded import load_capture


@dataclass(frozen=True, slots=True)
class GitHubErrorEntry:
    """One scripted GitHub error response."""

    status: int
    body: dict[str, Any]
    headers: dict[str, str] = field(default_factory=dict)
    provenance: str = "hand-written"


_REVIEWS_DOCS_URL: Final = (
    "https://docs.github.com/rest/pulls/reviews#create-a-review-for-a-pull-request"
)


def _recorded_entry(scenario: str) -> GitHubErrorEntry:
    """Return the ``github-rest`` capture ``scenario`` as an entry."""
    capture = load_capture("github-rest", scenario)
    status = capture.manifest["http_status"]
    if not isinstance(status, int) or capture.body is None:
        msg = f"github-rest/{scenario} is not a recorded error response"
        raise LookupError(msg)
    return GitHubErrorEntry(
        status=status,
        body=capture.body,
        headers=dict(capture.headers),
        provenance=f"recorded: github-rest/{scenario} ({capture.manifest['captured_on']})",
    )


def _primary_rate_limit_headers() -> dict[str, str]:
    """Return the recorded ``review_created`` headers with remaining forced to 0."""
    capture = load_capture("github-rest", "review_created")
    raw_headers = capture.manifest.get("headers") or {}
    headers = {str(name).lower(): str(value) for name, value in raw_headers.items()}
    headers["x-ratelimit-remaining"] = "0"
    return headers


_ENTRIES: Final[dict[str, GitHubErrorEntry]] = {
    "review_422_unanchorable_strings": _recorded_entry("review_422_unanchorable"),
    "review_422_mixed": _recorded_entry("review_422_mixed"),
    "review_422_commit_not_in_pr": _recorded_entry("review_422_commit_not_in_pr"),
    "review_422_comments_object_index": GitHubErrorEntry(
        status=422,
        body={
            "message": "Validation Failed",
            "errors": [
                {
                    "resource": "PullRequestReview",
                    "field": "comments",
                    "code": "invalid",
                    "index": 1,
                }
            ],
        },
    ),
    "review_422_comments_object_no_index": GitHubErrorEntry(
        status=422,
        body={
            "message": "Validation Failed",
            "errors": [{"resource": "PullRequestReview", "field": "comments", "code": "invalid"}],
        },
    ),
    "review_422_thread_object_no_index": GitHubErrorEntry(
        status=422,
        body={
            "message": "Validation Failed",
            "errors": [
                {
                    "resource": "PullRequestReview",
                    "field": "pull_request_review_thread.line",
                    "code": "invalid",
                }
            ],
        },
    ),
    "review_422_approve_rejected": GitHubErrorEntry(
        status=422,
        body={
            "message": "Unprocessable Entity",
            "errors": [{"resource": "PullRequestReview", "field": "event", "code": "invalid"}],
        },
    ),
    "review_422_own_pr_request_changes": GitHubErrorEntry(
        status=422,
        body={
            "message": "Unprocessable Entity",
            "errors": ["Review Can not request changes on your own pull request"],
            "documentation_url": _REVIEWS_DOCS_URL,
            "status": "422",
        },
    ),
    "review_422_own_pr_approve": _recorded_entry("review_422_approve_own_pr"),
    "review_422_no_errors": GitHubErrorEntry(
        status=422,
        body={"message": "Unprocessable Entity", "documentation_url": _REVIEWS_DOCS_URL},
    ),
    "secondary_rate_limit_403": GitHubErrorEntry(
        status=403,
        body={
            "message": (
                "You have exceeded a secondary rate limit. Please wait a few minutes "
                "before you try again."
            )
        },
        headers={"retry-after": "1"},
    ),
    "permission_403": GitHubErrorEntry(
        status=403,
        body={"message": "Resource not accessible by integration"},
    ),
    "rate_limit_429": GitHubErrorEntry(
        status=429,
        body={"message": "API rate limit exceeded for installation."},
        headers={"retry-after": "1"},
    ),
    "primary_rate_limit_403": GitHubErrorEntry(
        status=403,
        body={"message": "API rate limit exceeded for installation."},
        headers=_primary_rate_limit_headers(),
    ),
    "server_error_502": GitHubErrorEntry(
        status=502,
        body={"message": "Server Error"},
    ),
}

KINDS: Final[tuple[str, ...]] = tuple(_ENTRIES)


def github_error_entry(kind: str) -> GitHubErrorEntry:
    """Return the scripted entry (status, body, headers, provenance) for ``kind``."""
    return _ENTRIES[kind]


def github_error_body(kind: str) -> dict[str, Any]:
    """Return a fresh copy of the response body for ``kind``."""
    return deepcopy(_ENTRIES[kind].body)


def github_http_error(
    kind: str,
    *,
    method: str,
    url: str,
    headers: dict[str, str] | None = None,
) -> httpx.HTTPStatusError:
    """Return an ``httpx.HTTPStatusError`` carrying the body and headers for ``kind``.

    ``headers`` replaces the entry's headers when a test needs a different wait
    hint for the same body (for example a ``Retry-After`` beyond the budget).
    """
    entry = _ENTRIES[kind]
    request = httpx.Request(method, url)
    response = httpx.Response(
        entry.status,
        request=request,
        json=github_error_body(kind),
        headers=dict(entry.headers if headers is None else headers),
    )
    return httpx.HTTPStatusError(
        f"{entry.status} from scripted GitHub error {kind}",
        request=request,
        response=response,
    )


__all__ = [
    "KINDS",
    "GitHubErrorEntry",
    "github_error_body",
    "github_error_entry",
    "github_http_error",
]
