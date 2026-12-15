"""A workflow_dispatch run takes the trust tier of the pull request it names.

Plan 0019 W1.6: `derive_trust_tier` returned `trusted` for every
`workflow_dispatch` before reading the event's bound pull request. The rule:
a dispatch with a bound pull_request gets the tier a pull_request event for
that pull request gets; a dispatch naming an unbound pull request is untrusted;
a dispatch naming none stays trusted. `egress_trusted_for_host_networking` and
`_describe_head_status` follow the same rule.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from mergecraft.analyzers.sandbox import egress_trusted_for_host_networking
from mergecraft.analyzers.trust import derive_trust_tier
from mergecraft.config.trust_policy import (
    _describe_head_status,
    bind_target_pull_request,
    resolve_agent_sandbox_decision,
)
from tests.analyzers.support import FORK_PULL_REQUEST_EVENT, SAME_REPO_PULL_REQUEST_EVENT

_DISPATCH_NAMED = {"inputs": {"prompt": "Review pull request #42. Focus on security."}}
_DISPATCH_NONE = {"inputs": {}}


def _bound_dispatch(pull_event: dict[str, Any], number: int = 42) -> dict[str, Any]:
    pull = dict(pull_event["pull_request"])
    pull["number"] = number
    bound = bind_target_pull_request(_DISPATCH_NAMED, pull)
    bound["repository"] = {"full_name": "alexhawat/mergeCraft", "default_branch": "test"}
    return bound


@pytest.mark.xfail(reason="green after W6", strict=True)
def test_dispatch_bound_to_a_fork_pull_request_is_untrusted() -> None:
    bound = _bound_dispatch(FORK_PULL_REQUEST_EVENT)

    tier = derive_trust_tier(event=bound, event_name="workflow_dispatch", shell="restricted")

    assert tier == "untrusted"


@pytest.mark.xfail(reason="green after W6", strict=True)
def test_dispatch_naming_an_unbound_pull_request_is_untrusted() -> None:
    tier = derive_trust_tier(
        event=_DISPATCH_NAMED, event_name="workflow_dispatch", shell="restricted"
    )

    assert tier == "untrusted"


def test_dispatch_bound_to_a_same_repo_pull_request_is_trusted() -> None:
    bound = _bound_dispatch(SAME_REPO_PULL_REQUEST_EVENT)

    tier = derive_trust_tier(event=bound, event_name="workflow_dispatch", shell="restricted")

    assert tier == "trusted"


def test_dispatch_naming_no_pull_request_stays_trusted() -> None:
    tier = derive_trust_tier(
        event=_DISPATCH_NONE, event_name="workflow_dispatch", shell="restricted"
    )

    assert tier == "trusted"


def test_other_event_tiers_are_unchanged() -> None:
    assert (
        derive_trust_tier(
            event=SAME_REPO_PULL_REQUEST_EVENT, event_name="pull_request", shell="restricted"
        )
        == "trusted"
    )
    assert (
        derive_trust_tier(
            event=FORK_PULL_REQUEST_EVENT, event_name="pull_request", shell="restricted"
        )
        == "untrusted"
    )
    assert (
        derive_trust_tier(
            event=SAME_REPO_PULL_REQUEST_EVENT,
            event_name="pull_request_target",
            shell="restricted",
        )
        == "untrusted"
    )
    comment = {"issue": {"pull_request": {}}, "comment": {"author_association": "MEMBER"}}
    bound_comment = bind_target_pull_request(
        comment, dict(SAME_REPO_PULL_REQUEST_EVENT["pull_request"])
    )
    assert (
        derive_trust_tier(event=bound_comment, event_name="issue_comment", shell="restricted")
        == "trusted"
    )
    assert (
        derive_trust_tier(event=comment, event_name="issue_comment", shell="restricted")
        == "untrusted"
    )


def test_egress_policy_follows_the_same_dispatch_rule() -> None:
    bound_fork = _bound_dispatch(FORK_PULL_REQUEST_EVENT)
    bound_same = _bound_dispatch(SAME_REPO_PULL_REQUEST_EVENT)

    assert (
        egress_trusted_for_host_networking(event_name="workflow_dispatch", event=bound_fork)
        is False
    )
    assert (
        egress_trusted_for_host_networking(event_name="workflow_dispatch", event=bound_same) is True
    )
    assert (
        egress_trusted_for_host_networking(event_name="workflow_dispatch", event=_DISPATCH_NAMED)
        is False
    )
    assert (
        egress_trusted_for_host_networking(event_name="workflow_dispatch", event=_DISPATCH_NONE)
        is True
    )
    assert (
        egress_trusted_for_host_networking(
            event_name="pull_request_target", event=SAME_REPO_PULL_REQUEST_EVENT
        )
        is False
    )


@pytest.mark.xfail(reason="green after W6", strict=True)
def test_describe_head_status_treats_a_bound_dispatch_like_its_pull_request(
    tmp_path: Path,
) -> None:
    bound_same = _bound_dispatch(SAME_REPO_PULL_REQUEST_EVENT)
    decision = resolve_agent_sandbox_decision(
        event=bound_same,
        event_name="workflow_dispatch",
        config_root=tmp_path,
        head_sha="a" * 40,
        default_branch="test",
    )

    assert decision.head_status == "same-repo pull_request (alexhawat/mergeCraft)"


def test_describe_head_status_names_a_bound_fork_dispatch_as_fork() -> None:
    bound_fork = _bound_dispatch(FORK_PULL_REQUEST_EVENT)

    assert _describe_head_status("workflow_dispatch", bound_fork).startswith("fork (")
