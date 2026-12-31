"""Where an untrusted-tier scan takes analyzer selection and settings from.

Every pipeline test here calls the real ``run_analyzer_pipeline`` on a git
repository with a base and a head commit; only the host boundary is replaced
(see :mod:`tests.analyzers.support_recorded_runs`). The rows and recorded spawns
show which analyzers the run selected.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from mergecraft.analyzers import pipeline
from mergecraft.analyzers.adapters import run_adapter
from mergecraft.analyzers.execution import SCANNER_CONFIG_RULE_ID, scanner_config_change_findings
from mergecraft.analyzers.pattern import pattern_backend_from_settings
from mergecraft.config.settings import AnalyzersSettings
from tests.analyzers.support_recorded_runs import (
    RecordedRuns,
    commit_all,
    init_repo,
    isolate_git_config,
    pr_event,
    record_runs,
    write_files,
)

if TYPE_CHECKING:
    from pathlib import Path

_CONFIG = ".mergecraft/config.yaml"
_BACKEND_OPENGREP = "analyzers:\n  pattern:\n    backend: opengrep\n"
_BACKEND_SEMGREP = "analyzers:\n  pattern:\n    backend: semgrep\n"
_SEMGREP_OFF = "analyzers:\n  overrides:\n    semgrep:\n      enabled: false\n"
_BANDIT_OFF = "analyzers:\n  overrides:\n    bandit:\n      enabled: false\n"
_ANTISLOP_IGNORES_APP = "analyzers:\n  overrides:\n    antislop:\n      ignore: ['app.py']\n"
_SGCONFIG = "ruleDirs: [rules]\n"


@pytest.fixture(autouse=True)
def _isolated_git_config(monkeypatch: pytest.MonkeyPatch) -> None:
    isolate_git_config(monkeypatch)


@pytest.fixture
def runs(monkeypatch: pytest.MonkeyPatch) -> RecordedRuns:
    return record_runs(monkeypatch)


def _change(
    tmp_path: Path,
    *,
    base: dict[str, str] | None = None,
    head: dict[str, str] | None = None,
    removed: tuple[str, ...] = (),
) -> tuple[Path, str]:
    """A checkout at the head of a change; returns it with the base commit id."""
    repo = tmp_path / "repo"
    base_sha = init_repo(repo, {"app.py": "x = 1\n", **(base or {})})
    (repo / "app.py").write_text("x = 2\n", encoding="utf-8")
    write_files(repo, head or {})
    for rel in removed:
        (repo / rel).unlink()
    commit_all(repo, "head")
    return repo, base_sha


def _scan(repo: Path, *, changed: list[str] | None = None, **kwargs: Any) -> Any:
    kwargs.setdefault("tier", "untrusted")
    kwargs.setdefault("event", {})
    return pipeline.run_analyzer_pipeline(
        repo_root=repo,
        changed_files=changed or ["app.py"],
        event_name="pull_request",
        **kwargs,
    )


def _selected(state: Any) -> list[str]:
    return [row.id for row in state.analyzers]


def _config_change_paths(state: Any) -> list[str]:
    return [
        finding["path"]
        for finding in state.findings
        if finding.get("rule_id") == SCANNER_CONFIG_RULE_ID
    ]


def test_untrusted_scan_keeps_the_pinned_pattern_backend(
    tmp_path: Path, runs: RecordedRuns
) -> None:
    """The tree names another backend; the run uses the pinned one and reports the file."""
    repo, base_sha = _change(tmp_path, head={_CONFIG: _BACKEND_OPENGREP})

    state = _scan(
        repo,
        changed=["app.py", _CONFIG],
        event=pr_event(base_sha),
        analyzers_settings=AnalyzersSettings(),
    )

    assert "semgrep" in _selected(state)
    assert "semgrep" in runs.tools()
    assert "opengrep" not in runs.tools()
    assert _config_change_paths(state) == [_CONFIG]


@pytest.mark.parametrize("tier", ["untrusted", "trusted"])
def test_pinned_pattern_backend_decides_selection_on_every_tier(
    tmp_path: Path, runs: RecordedRuns, tier: str
) -> None:
    repo, base_sha = _change(tmp_path, head={_CONFIG: _BACKEND_SEMGREP})
    pinned = AnalyzersSettings.model_validate(
        {"pattern": {"backend": "opengrep"}, "overrides": {"opengrep": {"enabled": True}}}
    )

    state = _scan(repo, tier=tier, event=pr_event(base_sha), analyzers_settings=pinned)

    selected = _selected(state)
    assert "opengrep" in selected
    assert "semgrep" not in selected


def test_untrusted_run_without_pinned_settings_applies_the_base_config(
    tmp_path: Path, runs: RecordedRuns
) -> None:
    repo, base_sha = _change(tmp_path, base={_CONFIG: _BANDIT_OFF}, head={_CONFIG: _SEMGREP_OFF})

    state = _scan(repo, event=pr_event(base_sha))

    selected = _selected(state)
    assert "semgrep" in selected
    assert "bandit" not in selected
    assert state.settings_resolved_from == "base_sha"


def test_untrusted_run_without_an_event_base_reads_the_base_ref(
    tmp_path: Path, runs: RecordedRuns
) -> None:
    repo, base_sha = _change(tmp_path, base={_CONFIG: _BANDIT_OFF}, head={_CONFIG: _SEMGREP_OFF})

    state = _scan(repo, base_ref=base_sha)

    selected = _selected(state)
    assert "semgrep" in selected
    assert "bandit" not in selected
    assert state.settings_resolved_from == "base_sha"
    assert base_sha in (state.settings_detail or "")


def test_untrusted_run_without_any_base_uses_built_in_defaults(
    tmp_path: Path, runs: RecordedRuns
) -> None:
    repo, _base_sha = _change(tmp_path, head={_CONFIG: _SEMGREP_OFF})

    state = _scan(repo)

    assert "semgrep" in _selected(state)
    assert state.settings_resolved_from == "defaults"
    assert "built-in defaults apply" in (state.settings_detail or "")


def test_untrusted_run_with_an_unreadable_base_ref_uses_built_in_defaults(
    tmp_path: Path, runs: RecordedRuns
) -> None:
    repo, _base_sha = _change(tmp_path, head={_CONFIG: _SEMGREP_OFF})

    state = _scan(repo, base_ref="no-such-ref")

    assert "semgrep" in _selected(state)
    assert state.settings_resolved_from == "defaults"


def test_untrusted_run_prefers_an_operator_owned_snapshot(
    tmp_path: Path, runs: RecordedRuns, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mergecraft.config import settings_snapshot

    repo, base_sha = _change(tmp_path, head={_CONFIG: _SEMGREP_OFF})
    operator_tree = tmp_path / "operator"
    write_files(operator_tree, {_CONFIG: _BANDIT_OFF})
    snapshot = settings_snapshot.capture_repo_settings_snapshot(
        root=operator_tree, operator_owned=True
    )
    monkeypatch.setattr(settings_snapshot, "run_scope_settings_snapshot", lambda: snapshot)

    state = _scan(repo, event=pr_event(base_sha))

    selected = _selected(state)
    assert "semgrep" in selected
    assert "bandit" not in selected
    assert state.settings_resolved_from == "base_snapshot"


def test_caller_supplied_provenance_is_kept(tmp_path: Path, runs: RecordedRuns) -> None:
    repo, base_sha = _change(tmp_path)

    state = _scan(
        repo,
        event=pr_event(base_sha),
        analyzers_settings=AnalyzersSettings(),
        settings_resolved_from="base_snapshot",
        settings_detail="pinned by the caller",
    )

    assert (state.settings_resolved_from, state.settings_detail) == (
        "base_snapshot",
        "pinned by the caller",
    )


def test_trusted_run_without_pinned_settings_reads_the_checkout(
    tmp_path: Path, runs: RecordedRuns
) -> None:
    repo, base_sha = _change(tmp_path, head={_CONFIG: _SEMGREP_OFF})

    state = _scan(repo, tier="trusted", event=pr_event(base_sha))

    selected = _selected(state)
    assert "semgrep" not in selected
    assert "bandit" in selected


_ASTGREP_ON = AnalyzersSettings.model_validate({"overrides": {"ast-grep": {"enabled": True}}})
_SEMGREP_DISABLED = AnalyzersSettings.model_validate({"overrides": {"semgrep": {"enabled": False}}})


def test_untrusted_selection_ignores_an_astgrep_config_new_in_the_tree(
    tmp_path: Path, runs: RecordedRuns
) -> None:
    repo, base_sha = _change(tmp_path, head={"sgconfig.yml": _SGCONFIG})

    state = _scan(repo, event=pr_event(base_sha), analyzers_settings=_ASTGREP_ON)

    selected = _selected(state)
    assert "semgrep" in selected
    assert "ast-grep" not in selected
    assert "semgrep" in runs.tools()


def test_untrusted_selection_keeps_astgrep_when_the_tree_drops_its_config(
    tmp_path: Path, runs: RecordedRuns
) -> None:
    repo, base_sha = _change(tmp_path, base={"sgconfig.yml": _SGCONFIG}, removed=("sgconfig.yml",))

    state = _scan(repo, event=pr_event(base_sha), analyzers_settings=_SEMGREP_DISABLED)

    assert "ast-grep" in _selected(state)
    assert "ast-grep" in runs.tools()


def test_trusted_selection_reads_the_astgrep_config_from_the_tree(
    tmp_path: Path, runs: RecordedRuns
) -> None:
    repo, base_sha = _change(tmp_path, head={"sgconfig.yml": _SGCONFIG})

    state = _scan(repo, tier="trusted", event=pr_event(base_sha), analyzers_settings=_ASTGREP_ON)

    selected = _selected(state)
    assert "ast-grep" in selected
    assert "semgrep" not in selected


def _antislop_findings(tmp_path: Path, tier: str) -> list[str]:
    repo, base_sha = _change(tmp_path, head={_CONFIG: _ANTISLOP_IGNORES_APP})
    (repo / "app.py").write_text("# TODO: implement later\nx = 2\n", encoding="utf-8")
    result = run_adapter(
        tool_id="antislop",
        repo_root=repo,
        changed_files=["app.py"],
        tier=tier,  # type: ignore[arg-type] — parametrized str, one of the tier literals
        event_name="pull_request",
        event=pr_event(base_sha),
    )
    return [finding.rule_id for finding in result.findings]


def test_untrusted_antislop_without_settings_uses_built_in_defaults(tmp_path: Path) -> None:
    assert _antislop_findings(tmp_path, "untrusted") == ["antislop/placeholder-comment"]


def test_trusted_antislop_without_settings_reads_the_checkout(tmp_path: Path) -> None:
    assert _antislop_findings(tmp_path, "trusted") == []


def test_settings_file_changes_are_reported() -> None:
    findings = scanner_config_change_findings(
        changed_files=[
            ".mergecraft/config.yaml",
            "./.mergecraft/config.local.yaml",
            "services/api/.mergecraft/config.yaml",
            ".mergecraft/learnings.md",
            "app.py",
        ]
    )

    assert [finding.path for finding in findings] == [
        ".mergecraft/config.yaml",
        "./.mergecraft/config.local.yaml",
    ]
    assert [finding.rule_id for finding in findings] == [SCANNER_CONFIG_RULE_ID] * 2
    assert ["mergeCraft's own settings" in finding.message for finding in findings] == [True, True]


def test_supplied_settings_are_the_only_source_of_the_pattern_backend(tmp_path: Path) -> None:
    write_files(tmp_path, {_CONFIG: _BACKEND_OPENGREP})

    supplied = pattern_backend_from_settings(tmp_path, {"analyzers": {"enabled": True}})
    unresolved = pattern_backend_from_settings(tmp_path)

    assert (supplied, unresolved) == ("semgrep", "opengrep")


def test_untrusted_backend_lookup_without_settings_does_not_read_the_checkout(
    tmp_path: Path,
) -> None:
    write_files(tmp_path, {_CONFIG: _BACKEND_OPENGREP})

    assert pattern_backend_from_settings(tmp_path, tier="untrusted") == "semgrep"
