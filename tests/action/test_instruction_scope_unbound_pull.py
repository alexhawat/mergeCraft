"""An event that names a pull request the run could not bind proves no changed files.

``_run_start_instruction_scope`` lists the paths whose instruction content the
pull request changed. When the event names a pull request but carries no bound
``pull_request`` (a comment or dispatch run whose lookup failed), nothing proves
which files changed, so the listing is ``"*"``: every instruction file is
evidence. A run that names no pull request at all lists nothing, as before.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from mergecraft.action.review_dispatch import _run_start_instruction_scope


def _scope(event: dict[str, Any]) -> Any:
    ctx = SimpleNamespace(gh_event=event, tool_context=None)
    return asyncio.run(_run_start_instruction_scope(ctx))  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "event",
    [
        {"issue": {"number": 7, "pull_request": {"url": "https://example.invalid/pulls/7"}}},
        {"inputs": {"prompt": "Review pull request #7 please"}},
    ],
    ids=["comment-on-pull-request", "dispatch-naming-a-pull-request"],
)
def test_a_named_but_unbound_pull_request_makes_every_instruction_file_evidence(
    event: dict[str, Any],
) -> None:
    changed, review, untrusted = _scope(event)

    assert untrusted == "*"
    assert changed == []
    assert review is None


@pytest.mark.parametrize(
    "event",
    [
        {},
        {"issue": {"number": 7}},
        {"inputs": {"prompt": ""}},
        {"ref": "refs/heads/main"},
    ],
    ids=["empty", "comment-on-plain-issue", "dispatch-naming-nothing", "push"],
)
def test_a_run_that_names_no_pull_request_lists_nothing(event: dict[str, Any]) -> None:
    changed, review, untrusted = _scope(event)

    assert untrusted == ()
    assert changed == []
    assert review is None
