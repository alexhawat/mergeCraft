"""Async httpx GitHub REST + GraphQL client (Octokit-like thin wrapper)."""

from __future__ import annotations

import asyncio
import contextlib
import os
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Final
from urllib.parse import quote

import httpx
from loguru import logger
from tenacity import RetryCallState, retry, retry_base, wait_exponential_jitter

from mergecraft.config.settings import (
    RepoSettings,
    RunContextData,
    load_repo_settings,
)
from mergecraft.scm.types import LinkedIssue, ListedItems
from mergecraft.utils.retry_policy import (
    DEFAULT_STOP,
    is_safe_http_method,
    is_transient_http_error,
)
from mergecraft.utils.run_memo import RunMemo

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

DEFAULT_API_URL = "https://api.github.com"
DEFAULT_SERVER_URL = "https://github.com"
DEFAULT_ACCEPT = "application/vnd.github+json"
DEFAULT_API_VERSION = "2022-11-28"

# The issues a pull request closes. One page only: a pull request
# closing more issues than this is read as "not fully read" rather than as the
# first page, so criteria in an unread issue can never be silently skipped.
CLOSING_ISSUES_PAGE_SIZE = 25
_CLOSING_ISSUES_QUERY = """
query($owner: String!, $repo: String!, $number: Int!, $first: Int!) {
  repository(owner: $owner, name: $repo) {
    pullRequest(number: $number) {
      closingIssuesReferences(first: $first) {
        pageInfo { hasNextPage }
        nodes { number body author { login } }
      }
    }
  }
}
"""
GITHUB_LIST_PAGE_SIZE: Final[int] = 100
GITHUB_LIST_MAX_PAGES: Final[int] = 20


# The review-comment fields GitHub's create-review endpoint accepts. It maps
# ``comments[]`` onto the GraphQL ``DraftPullRequestReviewThread`` input and
# rejects the whole review with a 422 on any other key — the internal
# ``fingerprint`` sank every inline comment that way. The fingerprint still
# reaches GitHub as the hidden marker ``stamp_finding_fingerprint`` writes into
# the body, which is what dedup, carryover and thread resolution read back.
# REST also accepts the legacy diff-position anchor.
# https://docs.github.com/en/rest/pulls/reviews#create-a-review-for-a-pull-request
_GITHUB_REVIEW_COMMENT_FIELDS = (
    "path",
    "body",
    "line",
    "side",
    "start_line",
    "start_side",
    "position",
)


def github_review_request(payload: dict[str, Any]) -> dict[str, Any]:
    """Return ``payload`` with each inline comment cut down to the fields GitHub accepts."""
    comments = payload.get("comments")
    if not comments:
        return payload
    request = dict(payload)
    request["comments"] = [
        {key: comment[key] for key in _GITHUB_REVIEW_COMMENT_FIELDS if key in comment}
        for comment in comments
    ]
    return request


def _as_dict(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        msg = f"expected JSON object, got {type(data).__name__}"
        raise TypeError(msg)
    return data


def _as_list(data: Any) -> list[dict[str, Any]]:
    if not isinstance(data, list):
        msg = f"expected JSON array, got {type(data).__name__}"
        raise TypeError(msg)
    items: list[dict[str, Any]] = []
    for item in data:
        if not isinstance(item, dict):
            msg = f"expected JSON object rows, got {type(item).__name__}"
            raise TypeError(msg)
        items.append(item)
    return items


async def paginate_github_list_pages(
    fetch_page: Callable[[int], Awaitable[Any]],
    *,
    item_key: str,
    page_size: int = GITHUB_LIST_PAGE_SIZE,
    max_pages: int = GITHUB_LIST_MAX_PAGES,
) -> ListedItems:
    """Follow GitHub list pages until a short page or ``max_pages``.

    Each ``fetch_page(page)`` should return a JSON object with ``item_key``.
    A full page of ``page_size`` continues; a shorter page ends the walk so
    items past 100 are not silently dropped.

    ``incomplete`` is True when the walk hit ``max_pages`` on a full page,
    the payload was not an object, ``item_key`` was missing or not a list,
    a JSON array was returned where an object was expected, or non-dict
    rows were dropped — callers must not treat that as a complete catalog.
    """
    collected: list[dict[str, Any]] = []
    incomplete = False
    total_count: int | None = None
    for page in range(1, max_pages + 1):
        payload = await fetch_page(page)
        if (
            isinstance(payload, dict)
            and isinstance(payload.get("total_count"), int)
            and total_count is None
        ):
            total_count = payload["total_count"]
        if isinstance(payload, dict):
            raw_items: Any = payload.get(item_key)
            if not isinstance(raw_items, list):
                logger.warning(
                    "github list pagination: missing or non-list {} on object payload; "
                    "stopping without treating the list as complete",
                    item_key,
                )
                incomplete = True
                break
        else:
            logger.warning(
                "github list pagination: unexpected {} payload for {}; "
                "stopping without treating the list as complete",
                type(payload).__name__,
                item_key,
            )
            incomplete = True
            break
        page_len = len(raw_items)
        batch = [item for item in raw_items if isinstance(item, dict)]
        if len(batch) != page_len:
            incomplete = True
        collected.extend(batch)
        if page_len < page_size:
            break
        if page == max_pages:
            logger.warning(
                "github list pagination: hit max_pages={} with a full page of {} {}; "
                "results may be truncated",
                max_pages,
                page_size,
                item_key,
            )
            incomplete = True
    return ListedItems(items=collected, incomplete=incomplete, total_count=total_count)


class RepoContext:
    """Parsed ``owner`` / ``name`` from ``GITHUB_REPOSITORY``."""

    __slots__ = ("name", "owner")

    def __init__(self, owner: str, name: str) -> None:
        self.owner = owner
        self.name = name


def parse_repo_context(repository: str | None = None) -> RepoContext:
    """Parse repository context from ``GITHUB_REPOSITORY`` (``owner/name``)."""
    github_repo = repository if repository is not None else os.environ.get("GITHUB_REPOSITORY")
    if not github_repo:
        msg = "GITHUB_REPOSITORY environment variable is required"
        raise ValueError(msg)
    parts = github_repo.split("/")
    if len(parts) != 2 or not parts[0] or not parts[1]:
        msg = f"Invalid GITHUB_REPOSITORY format: {github_repo}. Expected 'owner/repo'"
        raise ValueError(msg)
    return RepoContext(owner=parts[0], name=parts[1])


def _default_api_base_url() -> str:
    """Resolve the GitHub REST base URL (GHES / Actions / E2E mock).

    Honours the runner-provided ``GITHUB_API_URL`` (standard GitHub Actions /
    GHES env) before falling back to ``https://api.github.com``. The W11 E2E
    gate points this at a fixture mock so PR CI never hits live GitHub or
    live LLMs (D6).
    """
    return (os.environ.get("GITHUB_API_URL") or DEFAULT_API_URL).rstrip("/")


def _default_server_url() -> str:
    """Resolve the GitHub web (HTML) host (GHES / Actions / E2E mock).

    Honours the runner-provided ``GITHUB_SERVER_URL`` (standard GitHub Actions
    / GHES env) before falling back to ``https://github.com``, with any
    trailing slash stripped. This is the *web* host used to build run links;
    the REST base is ``_default_api_base_url`` (``GITHUB_API_URL``).
    """
    return (os.environ.get("GITHUB_SERVER_URL") or DEFAULT_SERVER_URL).rstrip("/")


def usable_github_token(token: str) -> str:
    """Return a non-empty GitHub token, or ``""`` when missing or whitespace (#469)."""
    return token.strip()


# GitHub answers a primary or secondary rate limit with 403 (or 429), and says
# how long to wait in ``Retry-After`` or ``x-ratelimit-reset``. The client's
# read retry stops rather than waiting and re-sending when the requested wait is
# above this cap (D9); the uncapped wait is still reported by
# ``rate_limit_wait_s`` so callers with their own budget can decide.
# https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api
RATE_LIMIT_MAX_WAIT_S: Final[float] = 60.0
# A secondary limit without ``Retry-After``: GitHub asks for at least a minute.
_SECONDARY_RATE_LIMIT_WAIT_S: Final[float] = 60.0
_RATE_LIMIT_STATUSES: Final[frozenset[int]] = frozenset({403, 429})


def _is_secondary_rate_limit(response: httpx.Response) -> bool:
    try:
        text = response.text
    except (httpx.ResponseNotRead, UnicodeDecodeError):
        return False
    return "secondary rate limit" in text.lower()


def is_rate_limited_response(exc: BaseException) -> bool:
    """True when ``exc`` is a GitHub rate-limit refusal rather than a permission 403."""
    if not isinstance(exc, httpx.HTTPStatusError):
        return False
    response = exc.response
    if response.status_code not in _RATE_LIMIT_STATUSES:
        return False
    headers = response.headers
    return (
        "retry-after" in headers
        or headers.get("x-ratelimit-remaining") == "0"
        or _is_secondary_rate_limit(response)
    )


@dataclass(frozen=True, slots=True)
class RateLimitWait:
    """The wait GitHub asked for: seconds, UTC reset time, and whether it is a primary reset."""

    wait_s: float
    reset_at: datetime
    primary: bool


class GitHubRateLimitExceeded(httpx.HTTPStatusError):
    """A GitHub rate limit the caller stops on instead of waiting or re-sending (D9).

    Subclasses ``httpx.HTTPStatusError`` so existing publication failure handling
    keeps its HTTP refusal path; the message and attributes name the reset time
    in UTC and why the call stopped.
    """

    def __init__(
        self,
        *,
        request: httpx.Request,
        response: httpx.Response,
        reset_at: datetime,
        wait_s: float,
        budget_s: float,
        reason: str = "budget",
    ) -> None:
        reset_utc = reset_at.astimezone(UTC)
        rendered = reset_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
        if reason == "resends":
            detail = f"resend limit reached after waiting {wait_s:.1f}s"
        else:
            detail = f"wait {wait_s:.1f}s exceeds budget {budget_s:.1f}s"
        message = f"GitHub rate limit exceeded: reset at {rendered} (UTC); {detail}"
        super().__init__(message, request=request, response=response)
        self.reset_at = reset_utc
        self.wait_s = wait_s
        self.budget_s = budget_s
        self.reason = reason


def rate_limit_wait_details(exc: BaseException | None) -> RateLimitWait | None:
    """Return the uncapped wait, UTC reset time and source for a rate-limited response."""
    if exc is None or not is_rate_limited_response(exc):
        return None
    assert isinstance(exc, httpx.HTTPStatusError)  # narrowed by is_rate_limited_response
    headers = exc.response.headers
    now = datetime.now(tz=UTC)
    retry_after = headers.get("retry-after")
    if retry_after is not None:
        with contextlib.suppress(ValueError):
            wait = max(float(retry_after), 0.0)
            return RateLimitWait(wait, now + timedelta(seconds=wait), False)
    if headers.get("x-ratelimit-remaining") == "0":
        raw_reset = headers.get("x-ratelimit-reset")
        if raw_reset is not None:
            with contextlib.suppress(ValueError, OverflowError):
                epoch = float(raw_reset)
                reset_at = datetime.fromtimestamp(epoch, tz=UTC)
                return RateLimitWait(max(epoch - time.time(), 0.0), reset_at, True)
    if _is_secondary_rate_limit(exc.response):
        wait = _SECONDARY_RATE_LIMIT_WAIT_S
        return RateLimitWait(wait, now + timedelta(seconds=wait), False)
    return None


def rate_limit_wait_s(exc: BaseException | None) -> float | None:
    """Return the uncapped wait GitHub asked for on a rate-limited response, or ``None``."""
    details = rate_limit_wait_details(exc)
    return None if details is None else details.wait_s


class _WaitRateLimitOrExponentialJitter(wait_exponential_jitter):
    """Wait what GitHub's rate-limit headers ask for, else exponential backoff with jitter."""

    def __call__(self, retry_state: RetryCallState) -> float:
        outcome = retry_state.outcome
        hinted = rate_limit_wait_s(outcome.exception() if outcome is not None else None)
        if hinted is not None:
            return hinted
        return super().__call__(retry_state)


class _RetryGitHubTransient(retry_base):
    """Retry a transient or rate-limited failure of a safe or idempotent request.

    Safe methods (GET/HEAD/OPTIONS) retry as before. A POST retries only when it
    is a read-only GraphQL query sent to the client's GraphQL endpoint; a
    mutation, or any REST write, may have landed and is never re-sent.
    """

    def __call__(self, retry_state: RetryCallState) -> bool:
        outcome = retry_state.outcome
        if outcome is None or not outcome.failed:
            return False
        exc = outcome.exception()
        if exc is None or not (is_transient_http_error(exc) or is_rate_limited_response(exc)):
            return False
        method = retry_state.kwargs.get("method")
        if method is None and len(retry_state.args) >= 2:
            method = retry_state.args[1]
        if not isinstance(method, str):
            return False
        eligible = is_safe_http_method(method) or _is_graphql_query_request(retry_state)
        if not eligible:
            return False
        if is_rate_limited_response(exc):
            details = rate_limit_wait_details(exc)
            if details is not None and details.wait_s > RATE_LIMIT_MAX_WAIT_S:
                assert isinstance(exc, httpx.HTTPStatusError)
                raise GitHubRateLimitExceeded(
                    request=exc.request,
                    response=exc.response,
                    reset_at=details.reset_at,
                    wait_s=details.wait_s,
                    budget_s=RATE_LIMIT_MAX_WAIT_S,
                )
        return True


def _is_graphql_query_request(retry_state: RetryCallState) -> bool:
    """True when the failed ``_send`` was a GraphQL query (not a mutation)."""
    args = retry_state.args
    if len(args) < 3 or not isinstance(args[0], GitHubClient):
        return False
    method, path = args[1], args[2]
    if not isinstance(method, str) or method.upper() != "POST" or path != args[0].graphql_url:
        return False
    payload = retry_state.kwargs.get("json")
    query = payload.get("query") if isinstance(payload, dict) else None
    return isinstance(query, str) and _is_read_only_graphql(query)


def _is_read_only_graphql(document: str) -> bool:
    """True only when the document's first operation is a query (fail closed).

    Leading BOMs, whitespace, commas and ``#`` comments are skipped. Retry is
    allowed only for an explicit ``query`` operation or the ``{ ... }``
    shorthand; ``mutation``, ``subscription`` or anything unrecognised is
    never re-sent.
    """
    for line in document.lstrip("\ufeff").splitlines():
        stripped = line.strip().lstrip(",").strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("{"):
            return True
        keyword = stripped.split("(", 1)[0].split("{", 1)[0].split()[0]
        return keyword == "query"
    return False


class GitHubClient:
    """Thin async GitHub REST + GraphQL client backed by ``httpx.AsyncClient``."""

    def __init__(
        self,
        token: str,
        *,
        base_url: str | None = None,
        graphql_url: str | None = None,
        timeout: float = 60.0,
        user_agent: str = "mergeCraft",
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.run_memo = RunMemo()
        self.token = usable_github_token(token)
        self.base_url = (base_url or _default_api_base_url()).rstrip("/")
        # GHES exposes REST at /api/v3 and GraphQL at /api/graphql. An explicit
        # REST server must not inherit another runner's ambient GraphQL host.
        graphql_override = graphql_url or (
            os.environ.get("GITHUB_GRAPHQL_URL") if base_url is None else None
        )
        graphql_base = (
            self.base_url.removesuffix("/v3")
            if self.base_url.endswith("/api/v3")
            else self.base_url
        )
        self.graphql_url = graphql_override or (
            f"{graphql_base}/graphql" if self.base_url.endswith("/api/v3") else "/graphql"
        )
        self._owns_client = client is None
        headers = {
            "Accept": DEFAULT_ACCEPT,
            "X-GitHub-Api-Version": DEFAULT_API_VERSION,
            "User-Agent": user_agent,
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        self._headers = headers
        self._timeout = timeout
        self._injected_client = client
        # One transport per event loop. A single ``httpx.AsyncClient`` binds its
        # connection-pool primitives (``asyncio.Event``/locks) to whichever loop
        # first drives a request through it, so sharing one client across loops
        # raises "bound to a different event loop" on the second loop. This run
        # has two: the main loop and the MCP HTTP server's own loop in a daemon
        # thread (``mcp/server.py::_serve_in_thread``). Binding lazily *per loop*
        # keeps every caller on the same ``ScmProvider`` while giving each loop a
        # transport it owns. See PR #628, where the publish path lost both
        # check-runs — including ``mergecraft-approval`` — to exactly this.
        self._clients: dict[asyncio.AbstractEventLoop, httpx.AsyncClient] = {}

    def _new_client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self.base_url,
            headers=dict(self._headers),
            timeout=self._timeout,
        )

    def _active_client(self) -> httpx.AsyncClient:
        """Return the transport bound to the running loop, creating it on first use.

        An injected client is returned as-is: the caller owns its lifecycle and
        its loop affinity, and test seams depend on getting back the exact
        object they passed in.
        """
        if self._injected_client is not None:
            return self._injected_client
        loop = asyncio.get_running_loop()
        transport = self._clients.get(loop)
        if transport is None:
            transport = self._new_client()
            self._clients[loop] = transport
        return transport

    async def aclose(self) -> None:
        """Close every per-loop transport this client created.

        Only the transport belonging to the running loop can be closed cleanly;
        the rest are closed best-effort, since awaiting another loop's pool
        raises the very error this class exists to avoid. At most one such
        transport is ever left over, and the process exits at the end of a run.
        """
        self.run_memo.close()
        if not self._owns_client:
            return
        running = None
        with contextlib.suppress(RuntimeError):
            running = asyncio.get_running_loop()
        for loop, transport in list(self._clients.items()):
            if loop is running:
                await transport.aclose()
            else:
                with contextlib.suppress(Exception):
                    await transport.aclose()
        self._clients.clear()

    async def aclose_loop_transport(self) -> None:
        """Close and forget the transport bound to the running loop, if any.

        For callers that drive this client on a short-lived loop of their own
        (a worker thread's ``asyncio.run``): the transport must be closed inside
        that loop, before it ends, while the other loops' transports stay open.
        """
        if not self._owns_client:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        transport = self._clients.pop(loop, None)
        if transport is not None:
            await transport.aclose()

    async def __aenter__(self) -> GitHubClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    @retry(
        retry=_RetryGitHubTransient(),
        wait=_WaitRateLimitOrExponentialJitter(initial=0.5, max=8.0),
        stop=DEFAULT_STOP,
        reraise=True,
    )
    async def _send(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any = None,
        headers: dict[str, str] | None = None,
        follow_redirects: bool = False,
    ) -> httpx.Response:
        """Token-gated HTTP send with the same retry policy as :meth:`request`."""
        if not self.token:
            msg = "GitHub token is missing; cannot call the GitHub API"
            raise ValueError(msg)
        response = await self._active_client().request(
            method,
            path,
            params=params,
            json=json,
            headers=headers,
            follow_redirects=follow_redirects,
        )
        if response.status_code >= 400:
            logger.debug("GitHub {} {} -> {}", method, path, response.status_code)
            response.raise_for_status()
        return response

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        """Perform a REST request and return parsed JSON (or ``None`` for 204).

        Safe methods (GET/HEAD/OPTIONS) retry on transient 429/5xx/transport
        errors and on rate-limit 403s, with bounded exponential backoff + jitter
        or the wait ``Retry-After`` / ``x-ratelimit-reset`` asks for. A wait over
        ``RATE_LIMIT_MAX_WAIT_S`` is not waited out: the request stops with
        ``GitHubRateLimitExceeded``. Mutations (POST/PATCH/PUT/DELETE) are never
        retried blindly (W9.3 / ``#34``); the one POST that retries is a
        read-only GraphQL query to :attr:`graphql_url`.
        """
        changes_workflows = method.upper() not in {"GET", "HEAD", "OPTIONS"} and "/actions/" in path
        if changes_workflows:
            self._invalidate_workflow_snapshots()
        try:
            response = await self._send(method, path, params=params, json=json, headers=headers)
        finally:
            # A failed response can follow a successful server-side mutation.
            # Also evict readers that started while the mutation was in flight.
            if changes_workflows:
                self._invalidate_workflow_snapshots()
        if response.status_code == 204 or not response.content:
            return None
        return response.json()

    def _invalidate_workflow_snapshots(self) -> None:
        self.run_memo.clear(category="workflow-runs")
        self.run_memo.clear(category="workflow-artifacts")

    async def get(self, path: str, **kwargs: Any) -> Any:
        return await self.request("GET", path, **kwargs)

    async def post(self, path: str, **kwargs: Any) -> Any:
        return await self.request("POST", path, **kwargs)

    async def patch(self, path: str, **kwargs: Any) -> Any:
        return await self.request("PATCH", path, **kwargs)

    async def put(self, path: str, **kwargs: Any) -> Any:
        return await self.request("PUT", path, **kwargs)

    async def delete(self, path: str, **kwargs: Any) -> Any:
        return await self.request("DELETE", path, **kwargs)

    async def graphql(
        self,
        query: str,
        variables: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Execute a query against the server's separate GraphQL endpoint."""
        payload: dict[str, Any] = {"query": query}
        if variables is not None:
            payload["variables"] = variables
        # A query only reads, so ``_send`` retries it like a GET; a mutation never.
        data = await self.post(self.graphql_url, json=payload)
        if not isinstance(data, dict):
            msg = "unexpected GraphQL response"
            raise RuntimeError(msg)
        if data.get("errors"):
            msg = f"GraphQL errors: {data['errors']}"
            raise RuntimeError(msg)
        return data.get("data") or {}

    async def closing_issues(
        self, owner: str, repo: str, number: int
    ) -> tuple[LinkedIssue, ...] | None:
        """Return the issues pull request ``number`` closes, with their authors.

        Args:
            owner (str): Repository owner.
            repo (str): Repository name.
            number (int): Pull request number.

        Returns:
            tuple[LinkedIssue, ...] | None: One row per closing issue, in GitHub's
            order (a missing body is ``""``, a missing author ``""``); ``()`` when
            the pull request closes nothing; ``None`` when the answer is malformed
            or longer than one page, so a partial read is never mistaken for all
            of it.

        Raises:
            RuntimeError: GraphQL reported errors or answered with a non-object.
            httpx.HTTPError: The request itself failed.
        """
        data = await self.graphql(
            _CLOSING_ISSUES_QUERY,
            {"owner": owner, "repo": repo, "number": number, "first": CLOSING_ISSUES_PAGE_SIZE},
        )
        level: Any = data
        for key in ("repository", "pullRequest", "closingIssuesReferences"):
            level = level.get(key) if isinstance(level, dict) else None
        if not isinstance(level, dict):
            return None
        page_info = level.get("pageInfo")
        if not isinstance(page_info, dict) or page_info.get("hasNextPage") is not False:
            return None
        nodes = level.get("nodes")
        if not isinstance(nodes, list):
            return None
        issues: list[LinkedIssue] = []
        for node in nodes:
            if not isinstance(node, dict):
                return None
            issue_number = node.get("number")
            if not isinstance(issue_number, int) or isinstance(issue_number, bool):
                return None
            body = node.get("body")
            author = node.get("author")
            login = author.get("login") if isinstance(author, dict) else None
            issues.append(
                LinkedIssue(
                    number=issue_number,
                    author_login=login if isinstance(login, str) else "",
                    body=body if isinstance(body, str) else "",
                )
            )
        return tuple(issues)

    # --- repos ---

    async def get_repo(self, owner: str, repo: str) -> dict[str, Any]:
        return _as_dict(await self.get(f"/repos/{owner}/{repo}"))

    async def get_commit(self, owner: str, repo: str, ref: str) -> dict[str, Any]:
        return _as_dict(await self.get(f"/repos/{owner}/{repo}/commits/{ref}"))

    # --- issues ---

    async def get_issue(
        self, owner: str, repo: str, issue_number: int, **kwargs: Any
    ) -> dict[str, Any]:
        return _as_dict(await self.get(f"/repos/{owner}/{repo}/issues/{issue_number}", **kwargs))

    async def create_issue(
        self,
        owner: str,
        repo: str,
        *,
        title: str,
        body: str | None = None,
        labels: list[str] | None = None,
        **extra: Any,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"title": title, **extra}
        if body is not None:
            payload["body"] = body
        if labels is not None:
            payload["labels"] = labels
        return _as_dict(await self.post(f"/repos/{owner}/{repo}/issues", json=payload))

    async def update_issue(
        self,
        owner: str,
        repo: str,
        issue_number: int,
        **fields: Any,
    ) -> dict[str, Any]:
        return _as_dict(
            await self.patch(f"/repos/{owner}/{repo}/issues/{issue_number}", json=fields)
        )

    async def list_issue_comments(
        self,
        owner: str,
        repo: str,
        issue_number: int,
        **kwargs: Any,
    ) -> list[dict[str, Any]]:
        return _as_list(
            await self.get(
                f"/repos/{owner}/{repo}/issues/{issue_number}/comments",
                **kwargs,
            )
        )

    async def get_issue_comment(
        self,
        owner: str,
        repo: str,
        comment_id: int,
        **kwargs: Any,
    ) -> dict[str, Any]:
        return _as_dict(
            await self.get(f"/repos/{owner}/{repo}/issues/comments/{comment_id}", **kwargs)
        )

    async def create_issue_comment(
        self,
        owner: str,
        repo: str,
        issue_number: int,
        body: str,
    ) -> dict[str, Any]:
        return _as_dict(
            await self.post(
                f"/repos/{owner}/{repo}/issues/{issue_number}/comments",
                json={"body": body},
            )
        )

    async def update_issue_comment(
        self,
        owner: str,
        repo: str,
        comment_id: int,
        body: str,
    ) -> dict[str, Any]:
        return _as_dict(
            await self.patch(
                f"/repos/{owner}/{repo}/issues/comments/{comment_id}",
                json={"body": body},
            )
        )

    async def list_issues(
        self,
        owner: str,
        repo: str,
        **kwargs: Any,
    ) -> list[dict[str, Any]]:
        return _as_list(await self.get(f"/repos/{owner}/{repo}/issues", **kwargs))

    async def create_label(
        self,
        owner: str,
        repo: str,
        *,
        name: str,
        color: str = "ededed",
        description: str | None = None,
    ) -> dict[str, Any]:
        """Create a repository label; raises 422 when it already exists."""
        payload: dict[str, Any] = {"name": name, "color": color}
        if description is not None:
            payload["description"] = description
        return _as_dict(await self.post(f"/repos/{owner}/{repo}/labels", json=payload))

    async def add_labels(
        self,
        owner: str,
        repo: str,
        issue_number: int,
        labels: list[str],
    ) -> list[dict[str, Any]]:
        return _as_list(
            await self.post(
                f"/repos/{owner}/{repo}/issues/{issue_number}/labels",
                json={"labels": labels},
            )
        )

    # --- pull requests ---

    async def get_pull(self, owner: str, repo: str, pull_number: int) -> dict[str, Any]:
        return _as_dict(await self.get(f"/repos/{owner}/{repo}/pulls/{pull_number}"))

    async def update_pull(
        self,
        owner: str,
        repo: str,
        pull_number: int,
        **fields: Any,
    ) -> dict[str, Any]:
        return _as_dict(await self.patch(f"/repos/{owner}/{repo}/pulls/{pull_number}", json=fields))

    async def list_pull_files(
        self,
        owner: str,
        repo: str,
        pull_number: int,
        **kwargs: Any,
    ) -> list[dict[str, Any]]:
        return _as_list(
            await self.get(f"/repos/{owner}/{repo}/pulls/{pull_number}/files", **kwargs)
        )

    async def list_reviews(
        self,
        owner: str,
        repo: str,
        pull_number: int,
        **kwargs: Any,
    ) -> list[dict[str, Any]]:
        return _as_list(
            await self.get(f"/repos/{owner}/{repo}/pulls/{pull_number}/reviews", **kwargs)
        )

    async def get_review(
        self,
        owner: str,
        repo: str,
        pull_number: int,
        review_id: int,
        **kwargs: Any,
    ) -> dict[str, Any]:
        return _as_dict(
            await self.get(
                f"/repos/{owner}/{repo}/pulls/{pull_number}/reviews/{review_id}",
                **kwargs,
            )
        )

    async def create_review(
        self,
        owner: str,
        repo: str,
        pull_number: int,
        **fields: Any,
    ) -> dict[str, Any]:
        return _as_dict(
            await self.post(
                f"/repos/{owner}/{repo}/pulls/{pull_number}/reviews",
                json=github_review_request(fields),
            )
        )

    async def update_review(
        self, owner: str, repo: str, pull_number: int, review_id: int, body: str
    ) -> dict[str, Any]:
        return _as_dict(
            await self.put(
                f"/repos/{owner}/{repo}/pulls/{pull_number}/reviews/{review_id}",
                json={"body": body},
            )
        )

    async def delete_issue_comment(self, owner: str, repo: str, comment_id: int) -> None:
        await self.delete(f"/repos/{owner}/{repo}/issues/comments/{comment_id}")

    async def submit_review(
        self,
        owner: str,
        repo: str,
        pull_number: int,
        review_id: int,
        *,
        event: str,
        body: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"event": event}
        if body is not None:
            payload["body"] = body
        return _as_dict(
            await self.post(
                f"/repos/{owner}/{repo}/pulls/{pull_number}/reviews/{review_id}/events",
                json=payload,
            )
        )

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
        """Create or replace one pull request artifact (public-preview REST API).

        Sends ``PUT /repos/{owner}/{repo}/pulls/{pull_number}/artifacts/{name}``
        with the JSON body GitHub's ``gh-pr-artifact`` client sends: ``type``
        (``generic`` for Markdown or ``embedded_html`` for raw HTML), ``body``
        and, when given, the full ``commit_oid`` the artifact describes. A
        ``PUT`` is a mutation, so the client's retry wrapper never replays it
        automatically. Errors propagate for the caller to degrade gracefully.
        """
        if artifact_type not in {"generic", "embedded_html"}:
            msg = f"unsupported pull request artifact type: {artifact_type!r}"
            raise ValueError(msg)
        if not name.strip():
            msg = "pull request artifact name must not be blank"
            raise ValueError(msg)
        payload: dict[str, Any] = {"type": artifact_type, "body": body}
        if commit_oid:
            payload["commit_oid"] = commit_oid
        data = await self.put(
            f"/repos/{owner}/{repo}/pulls/{pull_number}/artifacts/{quote(name, safe='')}",
            json=payload,
        )
        if data is None:
            return {}
        return _as_dict(data)

    async def delete_pending_review(
        self,
        owner: str,
        repo: str,
        pull_number: int,
        review_id: int,
    ) -> dict[str, Any] | None:
        data = await self.delete(f"/repos/{owner}/{repo}/pulls/{pull_number}/reviews/{review_id}")
        return None if data is None else _as_dict(data)

    async def get_review_comment(
        self,
        owner: str,
        repo: str,
        comment_id: int,
        **kwargs: Any,
    ) -> dict[str, Any]:
        return _as_dict(
            await self.get(
                f"/repos/{owner}/{repo}/pulls/comments/{comment_id}",
                **kwargs,
            )
        )

    async def create_review_comment_reply(
        self,
        owner: str,
        repo: str,
        comment_id: int,
        body: str,
    ) -> dict[str, Any]:
        return _as_dict(
            await self.post(
                f"/repos/{owner}/{repo}/pulls/comments/{comment_id}/replies",
                json={"body": body},
            )
        )

    # --- statuses / checks ---

    async def create_status(
        self,
        owner: str,
        repo: str,
        sha: str,
        *,
        state: str,
        context: str,
        description: str | None = None,
        target_url: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"state": state, "context": context}
        if description is not None:
            payload["description"] = description
        if target_url is not None:
            payload["target_url"] = target_url
        return _as_dict(await self.post(f"/repos/{owner}/{repo}/statuses/{sha}", json=payload))

    async def list_check_suites_for_ref(
        self,
        owner: str,
        repo: str,
        ref: str,
        **kwargs: Any,
    ) -> dict[str, Any]:
        return _as_dict(
            await self.get(f"/repos/{owner}/{repo}/commits/{ref}/check-suites", **kwargs)
        )

    async def get_check_suite(
        self,
        owner: str,
        repo: str,
        check_suite_id: int,
    ) -> dict[str, Any]:
        return _as_dict(await self.get(f"/repos/{owner}/{repo}/check-suites/{check_suite_id}"))

    async def list_check_runs_for_ref(
        self,
        owner: str,
        repo: str,
        ref: str,
        **kwargs: Any,
    ) -> ListedItems:
        """List individual check runs for a commit ref (#36 gate evidence).

        ``list_check_suites_for_ref`` returns suites, whose conclusion is the
        rollup of every job in them. Gate substitution needs the *named* run —
        a repo declaring ``lint: "Verify (lint)"`` is pointing at one job, not
        at whether the whole suite went green.
        """
        extra = kwargs.pop("params", None) or {}

        async def _fetch_page(page: int) -> Any:
            params = {
                **extra,
                "per_page": GITHUB_LIST_PAGE_SIZE,
                "page": page,
            }
            return await self.get(
                f"/repos/{owner}/{repo}/commits/{ref}/check-runs",
                params=params,
                **kwargs,
            )

        listed = await paginate_github_list_pages(_fetch_page, item_key="check_runs")
        # Never overwrite GitHub's total_count with len(items): a truncated
        # walk would then look complete.
        total = listed.total_count
        if total is None and not listed.incomplete:
            total = len(listed.items)
        return ListedItems(
            items=listed.items,
            incomplete=listed.incomplete,
            total_count=total,
        )

    async def _fetch_workflow_runs(
        self,
        owner: str,
        repo: str,
        *,
        check_suite_id: int | None = None,
        head_sha: str | None = None,
    ) -> ListedItems:
        """Paginate ``/actions/runs`` with either check-suite or head-SHA filters."""
        if (check_suite_id is None) == (head_sha is None):
            msg = "exactly one of check_suite_id or head_sha must be set"
            raise ValueError(msg)

        params: dict[str, Any] = {}
        if check_suite_id is not None:
            params["check_suite_id"] = check_suite_id
        if head_sha is not None:
            params["head_sha"] = head_sha

        async def _fetch_page(page: int) -> Any:
            return await self.get(
                f"/repos/{owner}/{repo}/actions/runs",
                params={
                    **params,
                    "per_page": GITHUB_LIST_PAGE_SIZE,
                    "page": page,
                },
            )

        return await paginate_github_list_pages(_fetch_page, item_key="workflow_runs")

    async def _list_workflow_runs(
        self,
        owner: str,
        repo: str,
        *,
        check_suite_id: int | None = None,
        head_sha: str | None = None,
    ) -> ListedItems:
        return await self.run_memo.read(
            ("workflow-runs", owner, repo, check_suite_id, head_sha),
            lambda: self._fetch_workflow_runs(
                owner, repo, check_suite_id=check_suite_id, head_sha=head_sha
            ),
        )

    async def list_workflow_runs_for_check_suite(
        self,
        owner: str,
        repo: str,
        check_suite_id: int,
    ) -> ListedItems:
        """List workflow runs for a check suite (every page, not only the first 100)."""
        return await self._list_workflow_runs(owner, repo, check_suite_id=check_suite_id)

    async def _fetch_workflow_runs_for_branch(
        self,
        owner: str,
        repo: str,
        branch: str,
        *,
        workflow_id: int | None = None,
        event: str | None = None,
        per_page: int = 10,
    ) -> ListedItems:
        """List the newest completed workflow runs on ``branch`` (one page, newest first).

        Deliberately a single bounded page: callers want the *recent* history of one
        workflow on the base branch, not every run it ever had. ``incomplete`` is set
        when GitHub reports more runs than were returned. ``branch`` matches a run's
        ``head_branch``, which a fork PR can share with the base, so callers reading
        base-branch history pass ``event="push"``.
        """
        path = (
            f"/repos/{owner}/{repo}/actions/workflows/{workflow_id}/runs"
            if workflow_id is not None
            else f"/repos/{owner}/{repo}/actions/runs"
        )
        params: dict[str, Any] = {"branch": branch, "status": "completed", "per_page": per_page}
        if event is not None:
            params["event"] = event
        payload = await self.get(path, params=params)
        runs = payload.get("workflow_runs") if isinstance(payload, dict) else None
        items = [run for run in runs if isinstance(run, dict)] if isinstance(runs, list) else []
        total = payload.get("total_count") if isinstance(payload, dict) else None
        return ListedItems(
            items=items,
            incomplete=isinstance(total, int) and total > len(items),
            total_count=total if isinstance(total, int) else None,
        )

    async def list_workflow_runs_for_branch(
        self,
        owner: str,
        repo: str,
        branch: str,
        *,
        workflow_id: int | None = None,
        event: str | None = None,
        per_page: int = 10,
    ) -> ListedItems:
        """Share bounded base-branch history with matching query parameters."""
        return await self.run_memo.read(
            ("workflow-runs", owner, repo, branch, workflow_id, event, per_page),
            lambda: self._fetch_workflow_runs_for_branch(
                owner, repo, branch, workflow_id=workflow_id, event=event, per_page=per_page
            ),
        )

    async def list_workflow_runs_for_head_sha(
        self,
        owner: str,
        repo: str,
        head_sha: str,
    ) -> ListedItems:
        """List workflow runs for a commit SHA (every page, not only the first 100)."""
        return await self._list_workflow_runs(owner, repo, head_sha=head_sha)

    async def _fetch_workflow_run_artifacts(
        self,
        owner: str,
        repo: str,
        run_id: int,
    ) -> ListedItems:
        """List artifacts a workflow run uploaded (every page, not only the first 100)."""

        async def _fetch_page(page: int) -> Any:
            return await self.get(
                f"/repos/{owner}/{repo}/actions/runs/{run_id}/artifacts",
                params={"per_page": GITHUB_LIST_PAGE_SIZE, "page": page},
            )

        return await paginate_github_list_pages(_fetch_page, item_key="artifacts")

    async def list_workflow_run_artifacts(
        self,
        owner: str,
        repo: str,
        run_id: int,
    ) -> ListedItems:
        """Share the run's complete artifact listing across evidence consumers."""
        return await self.run_memo.read(
            ("workflow-artifacts", owner, repo, run_id),
            lambda: self._fetch_workflow_run_artifacts(owner, repo, run_id),
        )

    async def download_artifact_zip(
        self,
        owner: str,
        repo: str,
        artifact_id: int,
    ) -> bytes:
        """Download one artifact's zip archive, following GitHub's redirect."""
        response = await self._send(
            "GET",
            f"/repos/{owner}/{repo}/actions/artifacts/{artifact_id}/zip",
            headers={"Accept": DEFAULT_ACCEPT},
            follow_redirects=True,
        )
        return response.content

    async def download_workflow_run_logs(
        self,
        owner: str,
        repo: str,
        run_id: int,
    ) -> bytes:
        """Download one workflow run's log archive, following GitHub's redirect."""
        response = await self._send(
            "GET",
            f"/repos/{owner}/{repo}/actions/runs/{run_id}/logs",
            headers={"Accept": DEFAULT_ACCEPT},
            follow_redirects=True,
        )
        return response.content


async def resolve_run_context_data(
    client: GitHubClient,
    *,
    settings: RepoSettings | None = None,
    settings_path: str | None = None,
    repository: str | None = None,
) -> RunContextData:
    """Build ``RunContextData`` from local settings + GitHub ``repos.get``.

    Does **not** call mergecraft.com — the standalone context carries an empty
    ``api_token`` and its ``oss`` flag derived from ``repo.private``.
    """
    repo_ctx = parse_repo_context(repository)
    repo_settings = settings if settings is not None else load_repo_settings(settings_path)

    data = await client.get_repo(repo_ctx.owner, repo_ctx.name)
    private = bool(data.get("private"))

    return RunContextData.model_validate(
        {
            "repo": {"owner": repo_ctx.owner, "name": repo_ctx.name, "data": data},
            "repo_settings": repo_settings.model_dump(by_alias=True),
            "api_token": "",
            "oss": not private,
            "db_secrets": None,
        }
    )
