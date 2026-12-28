"""``.test_durations`` is an untracked CI cache, not a committed process artefact.

The weekly workflow regenerates it, validates the 95% coverage rule, and saves
it with ``actions/cache/save`` on the default branch; it never opens a pull
request. The sharded unit job restores it with ``actions/cache/restore`` and
runs without durations (printing a notice) when the cache misses.
"""

from __future__ import annotations

import subprocess
from typing import Any

from tests.ci.workflow_support import REPO_ROOT, job, load_workflow, read_text
from tests.docs.support import ci_steps, makefile_prerequisite_tokens

_DURATIONS = ".test_durations"


def _steps(doc: dict[str, Any], job_name: str) -> list[dict[str, Any]]:
    steps = job(doc, job_name).get("steps") or []
    assert isinstance(steps, list)
    return [step for step in steps if isinstance(step, dict)]


def _all_steps(doc: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        step
        for spec in (doc.get("jobs") or {}).values()
        if isinstance(spec, dict)
        for step in spec.get("steps") or []
        if isinstance(step, dict)
    ]


def test_durations_workflow_saves_cache() -> None:  # honesty: allow text-only workflow
    doc = load_workflow("test-durations.yml")
    text = (REPO_ROOT / ".github" / "workflows" / "test-durations.yml").read_text(encoding="utf-8")
    steps = _all_steps(doc)

    saves = [
        step
        for step in steps
        if str(step.get("uses", "")).startswith("actions/cache/save@")
        and _DURATIONS in str((step.get("with") or {}).get("path", ""))
    ]
    assert saves, "test-durations.yml must save .test_durations with actions/cache/save"
    assert (saves[0].get("with") or {}).get("key"), "cache save needs a key"
    assert "refs/heads/main" in str(saves[0].get("if", "")), (
        "the cache must only be saved from the default branch"
    )

    assert "scripts/check_test_durations.py" in text, (
        "test-durations.yml must validate the regenerated file with the 95% rule"
    )
    assert "gh pr create" not in text
    assert "git push" not in text
    assert steps
    assert not any("create-pull-request" in str(step.get("uses", "")) for step in steps)


def test_ci_shard_restores_the_durations_cache_and_notes_a_miss() -> None:
    doc = load_workflow("ci.yml")
    steps = _steps(doc, "test")

    restores = [
        (index, step)
        for index, step in enumerate(steps)
        if str(step.get("uses", "")).startswith("actions/cache/restore@")
        and _DURATIONS in str((step.get("with") or {}).get("path", ""))
    ]
    assert len(restores) == 1, "the shard job must restore .test_durations once"
    restore_index, restore = restores[0]
    assert (restore.get("with") or {}).get("key"), "cache restore needs a key"
    restore_id = str(restore.get("id", ""))
    assert restore_id, "the restore step needs an id so the miss can be reported"

    unit_index = next(
        index
        for index, step in enumerate(steps)
        if step.get("run") == "make test" and "matrix.python != '3.14'" in str(step.get("if"))
    )
    assert restore_index < unit_index, "restore must run before the unit shard"

    miss_steps = [
        step
        for step in steps
        if restore_id in str(step.get("if", ""))
        and "cache-matched-key" in str(step.get("if", ""))
        and "cache-hit" not in str(step.get("if", ""))
        and ("::notice" in str(step.get("run", "")) or "::warning" in str(step.get("run", "")))
    ]
    assert miss_steps, "a cache miss must print a notice or warning annotation"
    assert "duration" in str(miss_steps[0].get("run", "")).lower()


def test_coverage_gate_restores_the_durations_cache() -> None:
    shard_steps = _steps(load_workflow("ci.yml"), "coverage-gate-shard")
    restores = [
        step
        for step in shard_steps
        if str(step.get("uses", "")).startswith("actions/cache/restore@")
        and _DURATIONS in str((step.get("with") or {}).get("path", ""))
    ]
    assert len(restores) == 1, "each coverage shard must restore .test_durations once"
    assert (restores[0].get("with") or {}).get("restore-keys")
    gate_steps = _steps(load_workflow("ci.yml"), "coverage-gate")
    gate_restores = [
        step
        for step in gate_steps
        if str(step.get("uses", "")).startswith("actions/cache/restore@")
        and _DURATIONS in str((step.get("with") or {}).get("path", ""))
    ]
    assert gate_restores == [], "combine gate must not re-measure shards"


def test_ci_static_no_longer_names_the_durations_check() -> None:
    makefile = read_text("Makefile")
    assert "test-durations-check" not in makefile_prerequisite_tokens(makefile, "ci-static")
    assert "test-durations-check" not in ci_steps()


def test_durations_file_is_ignored_and_untracked() -> None:
    assert _DURATIONS in read_text(".gitignore")
    listed = subprocess.run(
        ["git", "ls-files", "--", _DURATIONS],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert listed.strip() == "", ".test_durations must not be tracked"
