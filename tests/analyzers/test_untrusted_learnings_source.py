"""Where a run that was handed no pinned learnings copy reads withdrawn findings from.

The tests call the real ``run_analyzer_pipeline`` on a git repository with a base
and a head commit, with ``shellcheck`` selected and its process recorded (see
:mod:`tests.analyzers.support_recorded_runs`): the one finding it reports is either
listed as withdrawn in a learnings file or not.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest

from mergecraft.analyzers import pipeline
from mergecraft.analyzers.adapters import run_adapter
from mergecraft.analyzers.registry import get_manifest
from mergecraft.config.settings import AnalyzersSettings
from mergecraft.review_taxonomy import WITHDRAWN_FINDINGS_HEADING
from tests.analyzers.support_recorded_runs import (
    commit_all,
    init_repo,
    isolate_git_config,
    pr_event,
    record_runs,
    write_files,
)

if TYPE_CHECKING:
    from pathlib import Path

_LEARNINGS = ".mergecraft/learnings.md"
_SCRIPT = "script.sh"
_RULE = "SC2086"
_REPORT = json.dumps(
    [{"file": _SCRIPT, "line": 2, "code": 2086, "level": "warning", "message": "Quote this."}]
)


@pytest.fixture(autouse=True)
def _only_shellcheck(monkeypatch: pytest.MonkeyPatch) -> None:
    isolate_git_config(monkeypatch)
    record_runs(monkeypatch, lambda _spawn: _REPORT)
    monkeypatch.setattr(pipeline, "detect_enabled", lambda **_: [get_manifest("shellcheck")])


def _withdrawal(tmp_path: Path) -> str:
    """A learnings file that lists the fixture's one finding as withdrawn."""
    probe = tmp_path / "probe"
    write_files(probe, {_SCRIPT: "#!/bin/sh\necho $1\n"})
    result = run_adapter(
        tool_id="shellcheck", repo_root=probe, changed_files=[_SCRIPT], tier="untrusted", event={}
    )
    marker = f"- fixture <!-- mergecraft-finding:v1:{result.findings[0].fingerprint} -->"
    return f"# Learnings\n\n{WITHDRAWN_FINDINGS_HEADING}\n\n{marker}\n"


def _change(
    tmp_path: Path, *, base_learnings: str = "", head_learnings: str = ""
) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    base_files = {_SCRIPT: "#!/bin/sh\n"}
    if base_learnings:
        base_files[_LEARNINGS] = base_learnings
    base_sha = init_repo(repo, base_files)
    write_files(repo, {_SCRIPT: "#!/bin/sh\necho $1\n"})
    if head_learnings:
        write_files(repo, {_LEARNINGS: head_learnings})
    commit_all(repo, "head")
    return repo, base_sha


def _reported_rules(repo: Path, **kwargs: Any) -> list[str]:
    kwargs.setdefault("tier", "untrusted")
    kwargs.setdefault("event", {})
    state = pipeline.run_analyzer_pipeline(
        repo_root=repo,
        changed_files=[_SCRIPT],
        event_name="pull_request",
        analyzers_settings=AnalyzersSettings(),
        **kwargs,
    )
    return [finding["rule_id"] for finding in state.findings]


def test_untrusted_run_does_not_apply_withdrawals_from_the_tree(tmp_path: Path) -> None:
    repo, base_sha = _change(tmp_path, head_learnings=_withdrawal(tmp_path))

    assert _reported_rules(repo, event=pr_event(base_sha)) == [_RULE]


def test_untrusted_run_applies_withdrawals_from_the_event_base(tmp_path: Path) -> None:
    repo, base_sha = _change(tmp_path, base_learnings=_withdrawal(tmp_path), head_learnings="x\n")

    assert _reported_rules(repo, event=pr_event(base_sha)) == []


def test_untrusted_run_applies_withdrawals_from_the_base_ref(tmp_path: Path) -> None:
    repo, base_sha = _change(tmp_path, base_learnings=_withdrawal(tmp_path), head_learnings="x\n")

    assert _reported_rules(repo, base_ref=base_sha) == []


def test_untrusted_run_without_a_base_applies_no_withdrawals(tmp_path: Path) -> None:
    repo, _base_sha = _change(tmp_path, head_learnings=_withdrawal(tmp_path))

    assert _reported_rules(repo) == [_RULE]


def test_pinned_learnings_text_wins_on_the_untrusted_tier(tmp_path: Path) -> None:
    repo, base_sha = _change(tmp_path)

    reported = _reported_rules(repo, event=pr_event(base_sha), learnings_text=_withdrawal(tmp_path))

    assert reported == []


def test_trusted_run_without_a_pinned_copy_reads_the_workspace(tmp_path: Path) -> None:
    repo, base_sha = _change(tmp_path, head_learnings=_withdrawal(tmp_path))

    assert _reported_rules(repo, tier="trusted", event=pr_event(base_sha)) == []
