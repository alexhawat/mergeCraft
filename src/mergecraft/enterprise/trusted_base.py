"""Resolve the operator-side config a run may take trust-sensitive settings from.

Enterprise controls (telemetry, residency allow-list, retention) and remote trace
sink destinations constrain the party that triggers a review, so on a non-trusted
run they are read from an operator-side source rather than from the checkout
under review. This module decides which config that is, the same way
:mod:`mergecraft.analyzers.settings_pin` does for analyzer settings:

* ``run_start`` — a trusted run with no PR base: the run-start settings are the
  operator's own tree;
* ``base_snapshot`` — a ``pull_request_target`` run: the run-start tree *is* the
  base checkout;
* ``base_sha`` — ``git show <base>:.mergecraft/config.yaml`` for events whose
  run-start tree is the PR head;
* ``workflow_commit`` — ``git show <commit>:.mergecraft/config.yaml`` at the
  commit the workflow ran from (``GITHUB_SHA``), for a non-trusted Action run on
  one of :data:`WORKFLOW_COMMIT_EVENTS` whose event carries no PR base (or whose
  PR base is not in the checkout). The commit is read by its full id, so the
  result does not depend on what the working tree holds;
* ``unreadable`` — an operator-side source exists but its config cannot be
  read; callers fail closed;
* ``none`` — a non-trusted run with no operator-side source at all (an offline
  review of a clone): nothing in the tree is operator-owned; callers fail closed.

When no explicit event is passed, the event is taken from the bound
:class:`~mergecraft.tracing.review_context.ReviewContext` (``trigger`` is the
event name the entry point recorded once) and, for an Action run, the
``GITHUB_EVENT_PATH`` payload. ``GITHUB_SHA`` is consulted only under a review
context bound by the Action entry point.

Exports:
    TrustedBase: The resolved operator-side settings and where they came from.
    WORKFLOW_COMMIT_EVENTS: Events whose workflow commit is an operator-side source.
    read_trusted_base: Resolve :class:`TrustedBase` for a run.
    context_trust_tier: The trust tier the bound review context reports.
    trusted_enterprise_block: The enterprise block an untrusted run may bind.
    reset_trusted_base_cache: Clear the per-process base-config cache (tests).
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, Literal

from loguru import logger

from mergecraft.enterprise.controls import EnterpriseSettings

if TYPE_CHECKING:
    from mergecraft.config.settings import RepoSettings

__all__ = [
    "WORKFLOW_COMMIT_EVENTS",
    "TrustedBase",
    "context_trust_tier",
    "read_trusted_base",
    "reset_trusted_base_cache",
    "trusted_enterprise_block",
]

TrustedBaseSource = Literal[
    "run_start", "base_snapshot", "base_sha", "workflow_commit", "unreadable", "none"
]

#: Action events for which ``GITHUB_SHA`` names a commit on the default branch,
#: or on a ref that only a repository writer can push or select. Pull-request
#: events are deliberately absent: their ``GITHUB_SHA`` is a merge commit that
#: includes the change under review, so they use the PR base only.
WORKFLOW_COMMIT_EVENTS: Final[frozenset[str]] = frozenset(
    {
        "check_suite",
        "issue_comment",
        "issues",
        "push",
        "repository_dispatch",
        "schedule",
        "workflow_dispatch",
        "workflow_run",
    }
)

#: A full SHA-1 or SHA-256 object id. Abbreviations, ref names and anything that
#: could be read as an option are not accepted as the workflow commit.
_FULL_COMMIT_ID: Final = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")

_BASE_CACHE: dict[tuple[str, str], RepoSettings] = {}


@dataclass(frozen=True, slots=True)
class TrustedBase:
    """Operator-side settings for a run, plus their provenance.

    Attributes:
        settings: The operator-side settings, or ``None`` when there are none
            (``unreadable`` / ``none``).
        source: Where ``settings`` were resolved from.
        detail: A human-readable reason for a fallback, when there is one.
        commit_missing: ``True`` when ``unreadable`` means the named commit is
            not in the checkout (as opposed to a config that is present but
            cannot be used).
    """

    settings: RepoSettings | None
    source: TrustedBaseSource
    detail: str | None = None
    commit_missing: bool = False

    @property
    def from_pr_head(self) -> bool:
        """Whether the run-start tree is the PR head (its config is not operator-owned)."""
        return self.source in ("base_sha", "unreadable")


def reset_trusted_base_cache() -> None:
    """Clear the per-process base-config cache (test isolation)."""
    _BASE_CACHE.clear()


def context_trust_tier() -> str | None:
    """Return the trust tier the bound review context reports, or ``None`` when unbound.

    The resolved ``trust_tier`` wins; before it is stamped (an Action run builds
    its tracer before trust resolution), the pre-binding ``raw_event_trust_floor``
    is used. A bound context with neither reports ``"untrusted"``.
    """
    from mergecraft.tracing.review_context import current_review_context

    ctx = current_review_context()
    if ctx is None:
        return None
    return ctx.trust_tier or ctx.raw_event_trust_floor or "untrusted"


def _context_event() -> tuple[dict[str, Any] | None, str]:
    """The event payload and event name for the bound review context."""
    from mergecraft.tracing.review_context import current_review_context

    ctx = current_review_context()
    if ctx is None:
        return None, ""
    event: dict[str, Any] | None = None
    if ctx.source == "action":
        try:
            from mergecraft.utils.payload import read_github_event

            event = read_github_event()
        except Exception as exc:  # an unreadable event file declares no PR base
            logger.debug("trusted base: event payload unreadable: {}", exc)
    return event, ctx.trigger


def _event_base(event: dict[str, Any] | None) -> tuple[str, str]:
    """Return ``(base sha, base ref)`` from a pull-request event; either may be empty."""
    pull = event.get("pull_request") if isinstance(event, dict) else None
    base = pull.get("base") if isinstance(pull, dict) else None
    if not isinstance(base, dict):
        return "", ""
    sha = base.get("sha")
    ref = base.get("ref")
    return (
        sha.strip() if isinstance(sha, str) else "",
        ref.strip() if isinstance(ref, str) else "",
    )


def _context_workflow_sha() -> str:
    """``GITHUB_SHA`` when the bound review context is an Action run, else empty."""
    from mergecraft.tracing.review_context import current_review_context

    ctx = current_review_context()
    if ctx is None or ctx.source != "action":
        return ""
    return os.environ.get("GITHUB_SHA", "")


def _workflow_commit(event_name: str, workflow_sha: str | None) -> str:
    """The full commit id the workflow ran from, or empty when it may not be used."""
    if event_name not in WORKFLOW_COMMIT_EVENTS:
        return ""
    candidate = (workflow_sha if workflow_sha is not None else _context_workflow_sha()).strip()
    return candidate if _FULL_COMMIT_ID.fullmatch(candidate) else ""


def _read_commit_config(
    repo_root: Path,
    sha: str,
    ref: str,
    *,
    source: Literal["base_sha", "workflow_commit"],
    what: str,
) -> TrustedBase:
    """Read ``.mergecraft/config.yaml`` at ``sha`` (or ``origin/<ref>``) from the checkout.

    Args:
        repo_root: Checkout that should hold the commit.
        sha: The commit id to read; preferred when it names a commit here.
        ref: A branch whose ``origin/<ref>`` is read when ``sha`` is not available.
        source: The provenance to report for a successful read.
        what: How to name the commit in a fallback reason.

    Returns:
        TrustedBase: The settings at the commit, or ``unreadable`` with the reason.
    """
    from mergecraft.analyzers.settings_pin import (
        _CONFIG_REL,
        _MAX_CONFIG_BYTES,
        _git,
        _resolvable_base,
        repo_settings_from_text,
    )
    from mergecraft.config.settings import default_settings

    # Only a read of the commit id itself is cached: ``origin/<ref>`` can move.
    key = (str(repo_root), sha)
    cached = _BASE_CACHE.get(key) if sha else None
    if cached is not None:
        return TrustedBase(cached, source)
    try:
        commit = _resolvable_base(repo_root, sha, ref)
        if commit is None:
            return TrustedBase(
                None, "unreadable", f"{what} is not available in the checkout", commit_missing=True
            )
        listed = _git(repo_root, "ls-tree", commit, "--", _CONFIG_REL)
        entry = listed.stdout.decode("utf-8", errors="replace").strip()
        if listed.returncode != 0:
            return TrustedBase(None, "unreadable", f"could not list {_CONFIG_REL} at {what}")
        if not entry:
            settings = default_settings()
        elif entry.split(maxsplit=1)[0] == "120000":
            return TrustedBase(None, "unreadable", f"{_CONFIG_REL} at {what} is a symlink")
        else:
            shown = _git(repo_root, "show", f"{commit}:{_CONFIG_REL}")
            if shown.returncode != 0 or len(shown.stdout) > _MAX_CONFIG_BYTES:
                return TrustedBase(
                    None, "unreadable", f"{_CONFIG_REL} at {what} is unreadable or too large"
                )
            settings = repo_settings_from_text(shown.stdout.decode("utf-8"))
    except Exception as exc:  # any doubt about the operator-side config fails closed
        return TrustedBase(None, "unreadable", f"the config at {what} could not be read ({exc})")
    if sha and commit == sha:
        _BASE_CACHE[key] = settings
    return TrustedBase(settings, source)


def read_trusted_base(
    run_start: RepoSettings | None,
    *,
    trust_tier: str | None,
    event: dict[str, Any] | None = None,
    event_name: str | None = None,
    repo_root: Path | None = None,
    workflow_sha: str | None = None,
) -> TrustedBase:
    """Resolve the operator-side settings for this run.

    A trusted run keeps its existing sources: the PR base when the event names
    one, otherwise the run-start settings. A non-trusted run uses, in order, the
    run-start tree of a ``pull_request_target`` run, the PR base of the event,
    and the commit the workflow ran from (only for :data:`WORKFLOW_COMMIT_EVENTS`,
    and only when the event names no PR base or that base is not in the
    checkout). When none of these yields a config, ``settings`` is ``None``.

    Args:
        run_start: The settings loaded from the run-start tree.
        trust_tier: The run's trust tier (``None`` is treated as untrusted).
        event: The bound event payload; ``None`` reads it from the review context.
        event_name: The event name; ``None`` reads it from the review context.
        repo_root: Checkout holding the operator-side commit (default: the cwd).
        workflow_sha: The full id of the commit the workflow ran from; ``None``
            reads ``GITHUB_SHA`` when the bound review context is an Action run.

    Returns:
        TrustedBase: The settings an operator-controlled source declares, or
        ``None`` settings with the reason when there is no such source.
    """
    if event is None and event_name is None:
        event, event_name = _context_event()
    name = event_name or ""
    if name == "pull_request_target":
        return TrustedBase(run_start, "base_snapshot")
    sha, ref = _event_base(event)
    trusted = trust_tier == "trusted"
    base: TrustedBase | None = None
    if sha or ref:
        root = (repo_root or Path.cwd()).resolve()
        base = _read_commit_config(root, sha, ref, source="base_sha", what="the PR base")
        if trusted or not base.commit_missing:
            return base
    elif trusted:
        return TrustedBase(run_start, "run_start")
    commit = _workflow_commit(name, workflow_sha)
    if commit:
        root = (repo_root or Path.cwd()).resolve()
        return _read_commit_config(
            root, commit, "", source="workflow_commit", what="the workflow commit"
        )
    if base is not None:
        return base
    return TrustedBase(None, "none", "no operator-side config for a non-trusted run")


def trusted_enterprise_block(base: TrustedBase) -> EnterpriseSettings:
    """Return the enterprise block an untrusted run binds.

    Telemetry, residency allow-list and retention come from ``base``. Proxy and
    CA are never taken from repository config on an untrusted run. When no
    operator-side config could be established — it exists but cannot be read,
    or there is none at all — remote telemetry is off for the run (fail closed).

    Args:
        base: The resolved operator-side settings.

    Returns:
        EnterpriseSettings: The block to bind.
    """
    if base.settings is not None:
        block = base.settings.enterprise
        return block.model_copy(update={"https_proxy": "", "no_proxy": "", "ca_file": None})
    if base.source == "unreadable":
        logger.warning("enterprise controls: {}; remote telemetry is off for this run", base.detail)
    else:
        logger.info("enterprise controls: {}; remote telemetry is off for this run", base.detail)
    return EnterpriseSettings(telemetry="off")
