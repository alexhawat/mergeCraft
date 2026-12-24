"""One source for the GitHub error bodies the publication tests answer with.

Every body in this module is **hand-written** to mirror the shapes GitHub's
documentation and the audit's captures describe. The ``provenance`` field on
each entry says so; a later plan replaces the entries with recorded captures
behind the same two functions, without touching a single test.

Kinds
-----
``review_422_unanchorable_strings``
    A review rejected because an inline comment's line is not part of the diff;
    GitHub sends ``errors`` as a list of strings, with no comment index.
``review_422_comments_object_index``
    The object form naming the failing comment's index.
``review_422_comments_object_no_index``
    The object form without an index.
``review_422_approve_rejected``
    A 422 on the review event itself (an APPROVE GitHub refuses), not an anchor
    problem.
``review_422_own_pr_request_changes`` / ``review_422_own_pr_approve``
    A 422 on the review event because the account that opened the pull request
    may not request changes on it or approve it; ``errors`` is a list of strings.
``review_422_no_errors``
    A 422 with a message and no ``errors`` list.
``secondary_rate_limit_403`` / ``rate_limit_429``
    Rate-limit refusals, with ``retry-after: 1`` so a test can assert the wait.
``server_error_502``
    A transient server error.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any, Final

import httpx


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

_ENTRIES: Final[dict[str, GitHubErrorEntry]] = {
    "review_422_unanchorable_strings": GitHubErrorEntry(
        status=422,
        body={
            "message": "Unprocessable Entity",
            "errors": [
                "Pull request review thread line must be part of the diff",
                "Pull request review thread diff hunk can't be blank",
            ],
        },
    ),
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
    "review_422_own_pr_approve": GitHubErrorEntry(
        status=422,
        body={
            "message": "Unprocessable Entity",
            "errors": ["Review Can not approve your own pull request"],
            "documentation_url": _REVIEWS_DOCS_URL,
            "status": "422",
        },
    ),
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
