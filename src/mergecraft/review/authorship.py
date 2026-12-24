"""mergeCraft authorship is the marker AND an expected publisher.

The rule and its threat model: ``docs/dev/self-review.md`` § Self-review App
token and approval lifecycle.

A review body that carries ``*via mergecraft*`` (or a ``mergecraft-finding:v1:``
marker) proves nothing on its own: anyone who can leave a PR review can paste
it. mergeCraft authorship is that marker **and** an author login the run is
known to publish as:

* the configured reviewer App's bot login (``<app-slug>[bot]``) — read from
  ``GET /app`` and, inside the Action, from the ``MERGECRAFT_REVIEWER_BOT_LOGIN``
  the review step declares;
* a caller PAT's login (``GET /user``) **only** when the run publishes with a
  PAT.

The shared Actions job bot (``github-actions[bot]``) is **never** accepted. It is
a shared identity, not an App identity: any same-repo collaborator with workflow
permissions can add a ``pull_request`` workflow on their branch that posts a
marker-bearing review as that login, moving the checkpoint to a commit of their
choosing. No marker, run id, or header can distinguish that forged review from a
real one, so job-token publication proves **nothing**. A run with no App and no
PAT therefore publishes no attributable identity at all: the expected-publisher
set is empty (fail-closed, P-6) and the withholding is stated once at ``warning``
naming the identity and the consequence (P-8). Configure the reviewer App or a
PAT to restore incremental checkpoints.

The set is built once per run and cached on the context. A lookup failure drops
that login; it never widens the match (P-6).
"""

from __future__ import annotations

import asyncio
import inspect
import os
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Any

from loguru import logger

if TYPE_CHECKING:
    from collections.abc import Coroutine

    from mergecraft.mcp.context import ToolContext
    from mergecraft.scm.protocol import ScmProvider

__all__ = [
    "GITHUB_ACTIONS_BOT_LOGIN",
    "MERGECRAFT_REVIEW_MARKERS",
    "expected_publisher_logins",
    "has_mergecraft_marker",
    "is_mergecraft_authored",
    "lookup_publisher_logins",
    "resolve_publisher_logins",
    "review_author_login",
]

# A mergeCraft-authored review carries the run footer, or — for a review whose
# body was suppressed — at least one finding marker.
MERGECRAFT_REVIEW_MARKERS: tuple[str, ...] = ("*via mergecraft*", "mergecraft-finding:v1:")

# The login the Actions job token publishes as. It is a **shared** identity that
# any same-repo collaborator can forge, so it is never added to the
# expected-publisher set; it is named only in the withheld-reason warning.
GITHUB_ACTIONS_BOT_LOGIN = "github-actions[bot]"


def has_mergecraft_marker(item: Mapping[str, Any]) -> bool:
    """Return True when ``item``'s body carries a mergeCraft marker."""
    body = str(item.get("body") or "")
    return any(marker in body for marker in MERGECRAFT_REVIEW_MARKERS)


def review_author_login(item: Mapping[str, Any]) -> str:
    """Return the casefolded author login of ``item``, or ``""`` when unnamed."""
    user = item.get("user")
    if not isinstance(user, Mapping):
        return ""
    return str(user.get("login") or "").strip().casefold()


def is_mergecraft_authored(item: Mapping[str, Any], *, publishers: frozenset[str]) -> bool:
    """Return True when ``item`` is a mergeCraft review by an expected publisher.

    Both halves are required (P-17 / TB-D7): the body must carry a mergeCraft
    marker **and** the author login must be in ``publishers``. An empty
    ``publishers`` set authorizes nothing, and an item with no named author is
    not attributable.
    """
    if not publishers:
        return False
    login = review_author_login(item)
    if not login:
        return False
    if login not in {publisher.casefold() for publisher in publishers}:
        return False
    return has_mergecraft_marker(item)


def expected_publisher_logins(ctx: ToolContext) -> frozenset[str]:
    """Return the logins a mergeCraft review may be authored by on this run.

    Built once per run and cached on ``ctx`` (TB-D7). Synchronous by contract so
    the pure callers (``last_reviewed_sha`` / ``review_round_index``) and the
    review-history filter can use it without a running loop; the single
    ``ctx.scm.get`` lookup is driven to completion internally.
    """
    cached = ctx.publisher_logins
    if cached is None:
        cached = _await_sync(resolve_publisher_logins(ctx))
    return cached


async def resolve_publisher_logins(ctx: ToolContext) -> frozenset[str]:
    """Cache the expected publisher logins on the review tool context."""
    if ctx.publisher_logins is None:
        ctx.publisher_logins = await lookup_publisher_logins(ctx.scm, ctx.github_installation_token)
    return ctx.publisher_logins


async def lookup_publisher_logins(
    scm: ScmProvider, publication_token: str | None
) -> frozenset[str]:
    """Resolve attributable publishers without using a review tool context.

    An App or PAT may prove mergeCraft authorship. The shared Actions job bot
    is withheld even when the workflow calls it the reviewer.
    """
    logins: set[str] = set()
    withheld_shared_bot = False

    # (1) The reviewer App's bot login. ``mergecraft.yml`` declares it in
    # ``MERGECRAFT_REVIEWER_BOT_LOGIN`` (``<app-slug>[bot]``, or an empty string
    # when no App minted); a client authenticated with the App JWT can instead
    # read it from ``GET /app``. Both are authorities the PR cannot write — as
    # long as the login is not the shared job bot itself.
    from mergecraft.config.env import ReviewEnv

    declared = ReviewEnv().reviewer_bot_login or ""
    if declared:
        if declared.casefold() == GITHUB_ACTIONS_BOT_LOGIN:
            # A no-App workflow historically declared the shared job bot here.
            # It is not an app identity, so it is withheld, never trusted.
            withheld_shared_bot = True
        else:
            logins.add(declared)
    # ``GET /app`` needs the App JWT, so once a real declared login answers the
    # question the probe can only fail; skip the round trip (and the caller's
    # event loop it blocks) instead of making it unconditionally. A withheld
    # shared-bot declaration answers nothing, so the probe still runs for it.
    app_slug = (
        ""
        if declared and declared.casefold() != GITHUB_ACTIONS_BOT_LOGIN
        else await _app_bot_slug(scm)
    )
    if app_slug:
        logins.add(f"{app_slug}[bot]")

    # (2) With no App identity, the publication token names the publisher:
    # ``GET /user`` answers with the login it acts as. Consult the **login**
    # first — the token's provenance cannot separate a caller PAT from the job
    # token, because a PAT supplied through the Action's ``token:`` input lands
    # in ``INPUT_TOKEN`` exactly like the job token does. Only the resolved
    # login can decide: a PAT (or App installation token) login is a publisher,
    # while the shared job bot answers ``github-actions[bot]`` — or refuses the
    # endpoint — and proves nothing.
    if not declared and not app_slug and not _app_configured():
        token = str(publication_token or "").strip()
        if token:
            viewer = await _viewer_login(scm)
            if viewer and viewer.casefold() != GITHUB_ACTIONS_BOT_LOGIN:
                logins.add(viewer)
            else:
                withheld_shared_bot = True

    # The shared Actions bot is a shared identity, so no path above may put it in
    # the set (MC-e4a36e). Enforce the invariant once, over every source, rather
    # than trusting each path to withhold it: ``_app_bot_slug`` would also yield
    # ``github-actions`` if ``GET /app`` ever answered for a job token.
    shared_bot = {login for login in logins if login.casefold() == GITHUB_ACTIONS_BOT_LOGIN}
    if shared_bot:
        logins -= shared_bot
        withheld_shared_bot = True

    # P-8 — an empty set is never silent, whichever way it emptied.
    if not logins:
        if withheld_shared_bot:
            logger.warning(
                "mergeCraft authorship withheld: the only identity this run can publish as is "
                "the shared Actions login {!r}, which any same-repo collaborator can forge. "
                "Incremental checkpoints and round counting are unavailable; configure the "
                "reviewer App (env GITHUB_APP_ID / GITHUB_APP_PRIVATE_KEY, set from the "
                "MERGECRAFT_APP_ID / MERGECRAFT_APP_PRIVATE_KEY secrets) or publish with a PAT.",
                GITHUB_ACTIONS_BOT_LOGIN,
            )
        else:
            logger.warning(
                "mergeCraft authorship unavailable: no publisher identity could be resolved "
                "for this run, so incremental checkpoints and round counting are unavailable. "
                "Configure the reviewer App (env GITHUB_APP_ID / GITHUB_APP_PRIVATE_KEY, set "
                "from the MERGECRAFT_APP_ID / MERGECRAFT_APP_PRIVATE_KEY secrets) or publish "
                "with a PAT."
            )

    logger.debug("expected mergeCraft publisher logins for this run: {}", sorted(logins))
    return frozenset(logins)


def _app_configured() -> bool:
    """True when this process holds reviewer-App credentials it could publish with."""
    return bool(
        os.environ.get("GITHUB_APP_ID", "").strip()
        and os.environ.get("GITHUB_APP_PRIVATE_KEY", "").strip()
    )


async def _app_bot_slug(scm: ScmProvider) -> str:
    """Return the reviewer App's bot slug from ``GET /app``, or ``""``."""
    try:
        payload = await _scm_get(scm, "/app")
    except Exception as err:  # advisory; a failed lookup must not widen the set
        logger.debug("reviewer App lookup failed; dropping its bot login: {}", err)
        return ""
    if isinstance(payload, dict):
        slug = str(payload.get("slug") or "").strip()
        if slug:
            return slug
    return ""


async def _viewer_login(scm: ScmProvider) -> str:
    """Return the login the publication token acts as (``GET /user``), or ``""``."""
    try:
        payload = await _scm_get(scm, "/user")
    except Exception as err:  # advisory; drop it, never widen
        logger.debug("PAT viewer lookup failed; dropping its login: {}", err)
        return ""
    if isinstance(payload, dict):
        return str(payload.get("login") or "").strip()
    return ""


async def _scm_get(scm: ScmProvider, path: str) -> Any:
    result = scm.get(path)
    return await result if inspect.isawaitable(result) else result


def _await_sync(awaitable: Coroutine[Any, Any, frozenset[str]]) -> frozenset[str]:
    """Run ``awaitable`` to completion from either a sync or async caller."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return _run_coroutine(awaitable)
    # A loop is already running: give the lookup its own loop in a worker.
    # ``.result()`` waits on the caller's thread, so a running loop on that thread
    # — an MCP tool coroutine — waits for the whole lookup. Async callers await
    # ``resolve_publisher_logins`` instead of calling this.
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(_run_coroutine, awaitable).result()


def _run_coroutine(awaitable: Coroutine[Any, Any, frozenset[str]]) -> frozenset[str]:
    """Run one awaitable to completion on a fresh event loop."""
    return asyncio.run(awaitable)
