"""On untrusted tiers, enterprise controls bind from the operator-side config.

Telemetry, the residency allow-list and retention come from the PR base
(``git show <base>:.mergecraft/config.yaml``), from the run-start tree on a
``pull_request_target`` run, or, for Action events that carry no PR base, from
the commit the workflow ran from. When none of these can be established remote
telemetry is off. Trusted runs keep binding their own settings.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from mergecraft.config.settings import RepoSettings, load_repo_settings
from mergecraft.enterprise.controls import EnterpriseSettings
from mergecraft.enterprise.runtime import (
    bind_enterprise_after_trust,
    current_enterprise_settings,
    remote_export_allowed,
    scoped_enterprise_binding,
)
from mergecraft.enterprise.trusted_base import WORKFLOW_COMMIT_EVENTS, read_trusted_base
from mergecraft.tracing.review_context import ReviewContext
from tests.enterprise.base_config_repo import (
    commit_config,
    make_pr_checkout,
    pull_request_event,
    write_event,
)

if TYPE_CHECKING:
    from pathlib import Path

_BASE = 'enterprise:\n  telemetry: "off"\n  allowedRegions: [eu]\n  retentionDays: 7\n'
_HEAD = 'enterprise:\n  telemetry: "on"\n  allowedRegions: [us]\n  retentionDays: 365\n'


def _head_settings(root: Path) -> RepoSettings:
    return load_repo_settings(root=root, load_learnings_files=False)


def test_untrusted_pr_binds_base_controls(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    base_sha = make_pr_checkout(root, base_config=_BASE, head_config=_HEAD)
    head = _head_settings(root)
    assert head.enterprise.allowed_regions == ("us",)

    bind_enterprise_after_trust(
        head,
        "untrusted",
        event=pull_request_event(base_sha),
        event_name="pull_request",
        repo_root=root,
    )

    bound = current_enterprise_settings()
    assert bound.allowed_regions == ("eu",)
    assert bound.telemetry == "off"
    assert bound.retention_days == 7
    assert remote_export_allowed() is False


def test_untrusted_pr_base_without_config_binds_defaults(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    base_sha = make_pr_checkout(root, base_config=None, head_config=_HEAD)

    bind_enterprise_after_trust(
        _head_settings(root),
        "untrusted",
        event=pull_request_event(base_sha),
        event_name="pull_request",
        repo_root=root,
    )

    assert current_enterprise_settings() == EnterpriseSettings()


def test_untrusted_pr_with_unreadable_base_turns_remote_telemetry_off(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    make_pr_checkout(root, base_config=_BASE, head_config=_HEAD)

    bind_enterprise_after_trust(
        _head_settings(root),
        "untrusted",
        event=pull_request_event("0" * 40, base_ref="missing-branch"),
        event_name="pull_request",
        repo_root=root,
    )

    bound = current_enterprise_settings()
    assert bound.telemetry == "off"
    assert bound.allowed_regions == ()
    assert bound.retention_days is None


def test_untrusted_run_without_operator_config_turns_remote_telemetry_off(tmp_path: Path) -> None:
    """An offline review of a clone: nothing in the tree is operator-owned."""
    root = tmp_path / "repo"
    make_pr_checkout(root, base_config=_BASE, head_config=_HEAD)

    bind_enterprise_after_trust(_head_settings(root), "untrusted")

    assert current_enterprise_settings() == EnterpriseSettings(telemetry="off")
    assert remote_export_allowed() is False


def test_pull_request_target_binds_run_start_controls(tmp_path: Path) -> None:
    """The run-start tree of a ``pull_request_target`` run is the base checkout."""
    root = tmp_path / "repo"
    make_pr_checkout(root, base_config=_HEAD, head_config=_BASE)
    run_start = _head_settings(root)

    bind_enterprise_after_trust(
        run_start,
        "untrusted",
        event=pull_request_event("0" * 40),
        event_name="pull_request_target",
        repo_root=root,
    )

    bound = current_enterprise_settings()
    assert bound.allowed_regions == ("eu",)
    assert bound.telemetry == "off"


def test_untrusted_tier_never_binds_checkout_proxy(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    base_sha = make_pr_checkout(
        root,
        base_config="enterprise:\n  httpsProxy: http://proxy.example.invalid:3128\n",
        head_config="enterprise: {}\n",
    )

    bind_enterprise_after_trust(
        _head_settings(root),
        "untrusted",
        event=pull_request_event(base_sha),
        event_name="pull_request",
        repo_root=root,
    )

    assert current_enterprise_settings().https_proxy == ""


def test_trusted_tier_binds_its_own_controls(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    base_sha = make_pr_checkout(root, base_config=_BASE, head_config=_HEAD)

    bind_enterprise_after_trust(
        _head_settings(root),
        "trusted",
        event=pull_request_event(base_sha),
        event_name="pull_request",
        repo_root=root,
    )

    assert current_enterprise_settings().allowed_regions == ("us",)


def test_untrusted_action_context_resolves_base_from_event_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Action call site passes no event: the review context and event file supply it."""
    from mergecraft.tracing.review_context import ReviewContext, bind_review_context

    root = tmp_path / "repo"
    base_sha = make_pr_checkout(root, base_config=_BASE, head_config=_HEAD)
    event_path = write_event(tmp_path / "event.json", pull_request_event(base_sha))
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_path))
    monkeypatch.chdir(root)

    context = ReviewContext(source="action", trigger="pull_request", trust_tier="untrusted")
    with bind_review_context(context):
        bind_enterprise_after_trust(_head_settings(root), "untrusted")

    assert current_enterprise_settings().allowed_regions == ("eu",)


def test_scoped_binding_under_untrusted_context_uses_base(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sink construction before trust resolution reads the base, not the checkout."""
    from mergecraft.tracing.review_context import ReviewContext, bind_review_context

    root = tmp_path / "repo"
    base_sha = make_pr_checkout(root, base_config=_BASE, head_config=_HEAD)
    event_path = write_event(tmp_path / "event.json", pull_request_event(base_sha))
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_path))
    monkeypatch.chdir(root)

    context = ReviewContext(
        source="action", trigger="pull_request", raw_event_trust_floor="untrusted"
    )
    with bind_review_context(context), scoped_enterprise_binding(_head_settings(root)):
        bound = current_enterprise_settings()
        assert bound.allowed_regions == ("eu",)
        assert remote_export_allowed() is False
    assert current_enterprise_settings() == EnterpriseSettings()


_OPERATOR_BLOCK = EnterpriseSettings(telemetry="off", allowedRegions=("eu",), retentionDays=7)
_TELEMETRY_OFF = EnterpriseSettings(telemetry="off")
_WORKFLOW = 'enterprise:\n  telemetry: "on"\n  allowedRegions: [ap]\n  retentionDays: 3\n'


def _bind_untrusted(
    root: Path,
    *,
    event: dict[str, object],
    event_name: str,
    workflow_sha: str | None,
) -> EnterpriseSettings:
    bind_enterprise_after_trust(
        _head_settings(root),
        "untrusted",
        event=event,
        event_name=event_name,
        repo_root=root,
        workflow_sha=workflow_sha,
    )
    return current_enterprise_settings()


@pytest.mark.parametrize("event_name", sorted(WORKFLOW_COMMIT_EVENTS))
def test_untrusted_event_without_pr_base_binds_workflow_commit_controls(
    tmp_path: Path, event_name: str
) -> None:
    root = tmp_path / "repo"
    operator_sha = make_pr_checkout(root, base_config=_BASE, head_config=_HEAD)

    bound = _bind_untrusted(root, event={}, event_name=event_name, workflow_sha=operator_sha)

    assert bound == _OPERATOR_BLOCK


def test_workflow_commit_events_are_the_expected_set() -> None:
    assert (
        frozenset(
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
        == WORKFLOW_COMMIT_EVENTS
    )


def test_workflow_commit_source_is_reported(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    operator_sha = make_pr_checkout(root, base_config=_BASE, head_config=_HEAD)

    base = read_trusted_base(
        _head_settings(root),
        trust_tier="untrusted",
        event={},
        event_name="schedule",
        repo_root=root,
        workflow_sha=operator_sha,
    )

    assert base.source == "workflow_commit"
    assert base.from_pr_head is False
    assert base.settings is not None
    assert base.settings.enterprise.allowed_regions == ("eu",)


def test_workflow_commit_without_config_binds_defaults(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    operator_sha = make_pr_checkout(root, base_config=None, head_config=_HEAD)

    bound = _bind_untrusted(root, event={}, event_name="issue_comment", workflow_sha=operator_sha)

    assert bound == EnterpriseSettings()


def test_pr_base_is_preferred_over_the_workflow_commit(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    base_sha = make_pr_checkout(root, base_config=_BASE, head_config=_HEAD)
    workflow_sha = commit_config(root, _WORKFLOW)

    bound = _bind_untrusted(
        root,
        event=pull_request_event(base_sha),
        event_name="issue_comment",
        workflow_sha=workflow_sha,
    )

    assert bound == _OPERATOR_BLOCK


def test_pr_base_missing_from_the_checkout_falls_back_to_the_workflow_commit(
    tmp_path: Path,
) -> None:
    root = tmp_path / "repo"
    operator_sha = make_pr_checkout(root, base_config=_BASE, head_config=_HEAD)

    bound = _bind_untrusted(
        root,
        event=pull_request_event("0" * 40, base_ref="missing-branch"),
        event_name="issue_comment",
        workflow_sha=operator_sha,
    )

    assert bound == _OPERATOR_BLOCK


def test_invalid_pr_base_config_does_not_fall_back_to_the_workflow_commit(
    tmp_path: Path,
) -> None:
    root = tmp_path / "repo"
    base_sha = make_pr_checkout(root, base_config="enterprise: [", head_config=_HEAD)
    workflow_sha = commit_config(root, _WORKFLOW)

    bound = _bind_untrusted(
        root,
        event=pull_request_event(base_sha),
        event_name="issue_comment",
        workflow_sha=workflow_sha,
    )

    assert bound == _TELEMETRY_OFF


@pytest.mark.parametrize(
    "event_name", ["pull_request", "pull_request_review", "pull_request_review_comment"]
)
def test_pull_request_events_never_use_the_workflow_commit(tmp_path: Path, event_name: str) -> None:
    root = tmp_path / "repo"
    make_pr_checkout(root, base_config=_BASE, head_config=_HEAD)
    workflow_sha = commit_config(root, _WORKFLOW)

    without_base = _bind_untrusted(root, event={}, event_name=event_name, workflow_sha=workflow_sha)
    missing_base = _bind_untrusted(
        root,
        event=pull_request_event("0" * 40, base_ref="missing-branch"),
        event_name=event_name,
        workflow_sha=workflow_sha,
    )

    assert without_base == _TELEMETRY_OFF
    assert missing_base == _TELEMETRY_OFF


@pytest.mark.parametrize("event_name", ["", "unknown", "merge_group", "release", "ISSUE_COMMENT"])
def test_unlisted_events_do_not_use_the_workflow_commit(tmp_path: Path, event_name: str) -> None:
    root = tmp_path / "repo"
    operator_sha = make_pr_checkout(root, base_config=_WORKFLOW, head_config=_HEAD)

    bound = _bind_untrusted(root, event={}, event_name=event_name, workflow_sha=operator_sha)

    assert bound == _TELEMETRY_OFF


@pytest.mark.parametrize(
    "commit",
    ["", "HEAD", "main", "refs/heads/main", "abc1234", "--output=config", "0" * 40, "g" * 40],
)
def test_only_a_full_commit_id_in_the_checkout_names_the_workflow_commit(
    tmp_path: Path, commit: str
) -> None:
    root = tmp_path / "repo"
    make_pr_checkout(root, base_config=_WORKFLOW, head_config=_WORKFLOW)

    bound = _bind_untrusted(root, event={}, event_name="schedule", workflow_sha=commit)

    assert bound == _TELEMETRY_OFF


def test_abbreviated_and_upper_case_commit_ids_are_not_accepted(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    operator_sha = make_pr_checkout(root, base_config=_WORKFLOW, head_config=_WORKFLOW)

    abbreviated = _bind_untrusted(
        root, event={}, event_name="schedule", workflow_sha=operator_sha[:39]
    )
    upper = _bind_untrusted(
        root, event={}, event_name="schedule", workflow_sha=operator_sha.upper()
    )

    assert abbreviated == _TELEMETRY_OFF
    assert upper == _TELEMETRY_OFF


def test_invalid_workflow_commit_config_turns_remote_telemetry_off(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    operator_sha = make_pr_checkout(root, base_config="enterprise: [", head_config=_HEAD)

    bound = _bind_untrusted(root, event={}, event_name="schedule", workflow_sha=operator_sha)

    assert bound == _TELEMETRY_OFF


def test_trusted_tier_ignores_the_workflow_commit(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    operator_sha = make_pr_checkout(root, base_config=_BASE, head_config=_HEAD)

    bind_enterprise_after_trust(
        _head_settings(root),
        "trusted",
        event={},
        event_name="schedule",
        repo_root=root,
        workflow_sha=operator_sha,
    )

    assert current_enterprise_settings().allowed_regions == ("us",)


def _action_context(trigger: str, *, source: str = "action") -> ReviewContext:
    return ReviewContext(source=source, trigger=trigger, trust_tier="untrusted")


def test_action_context_supplies_the_workflow_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The commit id comes from the Action environment when the context is an Action run."""
    from mergecraft.tracing.review_context import bind_review_context

    root = tmp_path / "repo"
    operator_sha = make_pr_checkout(root, base_config=_BASE, head_config=_HEAD)
    event_path = write_event(tmp_path / "event.json", {"issue": {"number": 7}})
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_path))
    monkeypatch.setenv("GITHUB_SHA", operator_sha)
    monkeypatch.chdir(root)

    with bind_review_context(_action_context("issue_comment")):
        bind_enterprise_after_trust(_head_settings(root), "untrusted")

    assert current_enterprise_settings() == _OPERATOR_BLOCK


def test_action_context_with_explicit_event_supplies_the_workflow_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mergecraft.tracing.review_context import bind_review_context

    root = tmp_path / "repo"
    operator_sha = make_pr_checkout(root, base_config=_BASE, head_config=_HEAD)
    monkeypatch.setenv("GITHUB_SHA", operator_sha)

    with bind_review_context(_action_context("schedule")):
        bind_enterprise_after_trust(
            _head_settings(root), "untrusted", event={}, event_name="schedule", repo_root=root
        )

    assert current_enterprise_settings() == _OPERATOR_BLOCK


@pytest.mark.parametrize("source", ["cli", ""])
def test_commit_id_from_the_environment_is_ignored_outside_an_action_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    from mergecraft.tracing.review_context import bind_review_context

    root = tmp_path / "repo"
    operator_sha = make_pr_checkout(root, base_config=_WORKFLOW, head_config=_HEAD)
    monkeypatch.setenv("GITHUB_SHA", operator_sha)
    monkeypatch.chdir(root)

    with bind_review_context(_action_context("schedule", source=source)):
        bind_enterprise_after_trust(
            _head_settings(root), "untrusted", event={}, event_name="schedule", repo_root=root
        )

    assert current_enterprise_settings() == _TELEMETRY_OFF


def test_commit_id_from_the_environment_is_ignored_without_a_review_context(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "repo"
    operator_sha = make_pr_checkout(root, base_config=_WORKFLOW, head_config=_HEAD)
    monkeypatch.setenv("GITHUB_SHA", operator_sha)

    bound = _bind_untrusted(root, event={}, event_name="schedule", workflow_sha=None)

    assert bound == _TELEMETRY_OFF


def test_scoped_binding_under_untrusted_action_context_uses_the_workflow_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sink construction before trust resolution reads the workflow commit."""
    from mergecraft.tracing.review_context import ReviewContext, bind_review_context

    root = tmp_path / "repo"
    operator_sha = make_pr_checkout(root, base_config=_BASE, head_config=_HEAD)
    event_path = write_event(tmp_path / "event.json", {"issue": {"number": 7}})
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_path))
    monkeypatch.setenv("GITHUB_SHA", operator_sha)
    monkeypatch.chdir(root)

    context = ReviewContext(
        source="action", trigger="issue_comment", raw_event_trust_floor="untrusted"
    )
    with bind_review_context(context), scoped_enterprise_binding(_head_settings(root)):
        bound = current_enterprise_settings()
        assert bound == _OPERATOR_BLOCK
        assert remote_export_allowed() is False
    assert current_enterprise_settings() == EnterpriseSettings()


def test_scoped_binding_under_untrusted_context_without_operator_config_is_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mergecraft.tracing.review_context import ReviewContext, bind_review_context

    root = tmp_path / "repo"
    make_pr_checkout(root, base_config=_HEAD, head_config=_HEAD)
    monkeypatch.chdir(root)

    context = ReviewContext(source="cli", trust_tier="untrusted")
    with bind_review_context(context), scoped_enterprise_binding(_head_settings(root)):
        assert current_enterprise_settings() == _TELEMETRY_OFF
        assert remote_export_allowed() is False


def test_prep_binding_passes_the_event_to_the_operator_side_lookup(tmp_path: Path) -> None:
    from mergecraft.review.pipeline.prep import bind_filtered_execution_settings

    root = tmp_path / "repo"
    base_sha = make_pr_checkout(root, base_config=_BASE, head_config=_HEAD)

    skip_reason = bind_filtered_execution_settings(
        _head_settings(root),
        "untrusted",
        {},
        event=pull_request_event(base_sha),
        event_name="issue_comment",
        repo_root=root,
    )

    assert skip_reason == ""
    assert current_enterprise_settings() == _OPERATOR_BLOCK
