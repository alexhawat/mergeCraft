"""Measured sizing contracts for split review (P3).

These tests drive the offline measurement reducer and the committed sizing
table reader/selector against tiny synthetic repositories and synthetic
observations only. No live provider, credential or network call is involved.
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from mergecraft.evidence.diff_coverage import parse_diff_toc
from scripts import split_review
from tests.ci.workflow_support import job, load_workflow

_BINDING: dict[str, str] = {
    "model": "opencode-go/deepseek-v4.1-flash",
    "harness": "opencode",
    "harness_version": "2.5.1",
    "action_image": "sha256:" + "1" * 64,
    "coverage_implementation": "mergecraft-coverage-v1",
}
_TABLE_KIND = "mergecraft-split-sizing-table"
_INPUT_KIND = "mergecraft-split-sizing-input"
_METHOD = "wilson-one-sided-95"
_DATE = "2026-12-22"
_HEAD_A = "a" * 40
_HEAD_B = "b" * 40
_REFUSED = (
    "Client error '403 Forbidden' for url 'https://api.github.com/repos/o/r/pulls/1/reviews'\n"
    "For more information check: https://developer.mozilla.org/"
)


def _measure_module() -> Any:
    spec = importlib.util.find_spec("scripts.measure_split_sizing")
    assert spec is not None, "scripts/measure_split_sizing.py is not implemented"
    module = importlib.import_module("scripts.measure_split_sizing")
    for name in ("measure", "wilson_lower_bound"):
        assert callable(getattr(module, name, None)), f"measure_split_sizing.{name} is missing"
    return module


def _packet(
    *,
    head: str = _HEAD_A,
    verdict: str = "approve",
    decision: str = "neutral",
    uncovered: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "change_id": "o/r#1",
        "reviewed_head_sha": head,
        "agent_terminal_verdict": verdict,
        "decision": {"verdict": decision},
        "triage": {"tier": "full"},
        "findings": [],
        "draft_notes": [],
        "trajectory": {
            "tool_calls": [
                {
                    "tool": "orchestrator.publish_review",
                    "ok": False,
                    "error": f"HTTPStatusError: {_REFUSED}",
                }
            ]
        },
        "coverage": {
            "uncovered": uncovered or [],
            "hunks_total": 1,
            "added_lines_total": 1,
        },
    }


def _part_record(part: int, status: str, *, head: str = _HEAD_A) -> dict[str, Any]:
    if status == "provider":
        return {
            "part": part,
            "outcome": "failure",
            "result": json.dumps(
                {"outcome": "infra_error", "error": {"message": "provider 503 outage"}}
            ),
            "packet": None,
        }
    if status == "budget":
        return {
            "part": part,
            "outcome": "failure",
            "result": json.dumps(
                {"outcome": "inconclusive", "error": {"message": "token budget reached"}}
            ),
            "packet": _packet(head=head),
        }
    if status == "outcome_success":
        return {
            "part": part,
            "outcome": "success",
            "result": json.dumps({"outcome": "success"}),
            "packet": _packet(head=head),
        }
    if status == "objection":
        return {
            "part": part,
            "outcome": "failure",
            "result": json.dumps({"outcome": "infra_error", "error": {"message": _REFUSED}}),
            "packet": _packet(head=head, verdict="request_changes"),
        }
    assert status == "complete", f"unknown synthetic status {status!r}"
    return {
        "part": part,
        "outcome": "failure",
        "result": json.dumps({"outcome": "infra_error", "error": {"message": _REFUSED}}),
        "packet": _packet(head=head),
    }


def _run(
    run_id: str | int,
    statuses: list[str],
    *,
    change_id: str = "o/r#1",
    head: str = _HEAD_A,
    run_kind: str = "manual",
    superseded: bool = False,
    binding: dict[str, str] | None = None,
    hunks: int = 10,
    diff_lines: int = 100,
    evidence_prefix: str | None = None,
) -> dict[str, Any]:
    prefix = evidence_prefix or f"run-{run_id}"
    parts = [
        {
            "part": number,
            "first_line": 1,
            "last_line": 10,
            "ranges": [[1, 10]],
            "rows": [["a.py", 1, 1]],
        }
        for number in range(1, len(statuses) + 1)
    ]
    records = [
        {
            "part": number,
            "attempt": 1,
            "evidence_id": f"{prefix}-part-{number}",
            "hunks": hunks,
            "diff_lines": diff_lines,
            "record": _part_record(number, status, head=head),
        }
        for number, status in enumerate(statuses, start=1)
    ]
    return {
        "run_id": str(run_id),
        "change_id": change_id,
        "head_sha": head,
        "run_kind": run_kind,
        "superseded": superseded,
        "binding": dict(binding or _BINDING),
        "plan": {
            "head_sha": head,
            "hunks_total": 1,
            "added_lines_total": 1,
            "parts": parts,
        },
        "records": records,
    }


def _dataset(
    runs: list[dict[str, Any]],
    *,
    current_heads: dict[str, str] | None = None,
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "schemaVersion": 1,
        "kind": _INPUT_KIND,
        "runs": runs,
    }
    if current_heads is not None:
        data["current_heads"] = current_heads
    return data


def _many_runs(
    count: int,
    *,
    completed: int | None = None,
    statuses: list[str] | None = None,
    **run_kwargs: Any,
) -> list[dict[str, Any]]:
    """Return runs of two parts each, totalling ``count`` observations."""
    choices = statuses or []
    completed_count = count if completed is None else completed
    observations = [
        choices[index % len(choices)]
        if choices
        else ("complete" if index < completed_count else "budget")
        for index in range(count)
    ]
    runs: list[dict[str, Any]] = []
    kwargs = dict(run_kwargs)
    prefix = kwargs.pop("evidence_prefix", None)
    for offset in range(0, count, 2):
        chunk = observations[offset : offset + 2]
        number = offset // 2 + 1
        run_id = f"{prefix}-{number}" if prefix else number
        run_prefix = f"{prefix}-{number}" if prefix else f"run-{number}"
        runs.append(_run(run_id, chunk, evidence_prefix=run_prefix, **kwargs))
    return runs


def _row(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        **_BINDING,
        "max_part_hunks": 10,
        "max_part_diff_lines": 100,
        "measured_parts": 200,
        "completed_parts": 190,
        "lower_bound": 0.9181081670817905,
        "method": _METHOD,
        "date": _DATE,
    }
    row.update(overrides)
    return row


def _table(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "schemaVersion": 1,
        "kind": _TABLE_KIND,
        "method": _METHOD,
        "minSamples": 200,
        "targetCompletion": 0.9,
        "rows": rows,
    }


class _Repo:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.git("init", "-q", "-b", "base")

    def git(self, *args: str) -> str:
        identity = ("-c", "user.name=t", "-c", "user.email=t@example.com")
        return subprocess.run(
            ["git", *identity, *args],
            cwd=self.path,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    def write(self, relative: str, text: str) -> None:
        target = self.path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    def commit(self, message: str) -> str:
        self.git("add", "-A")
        self.git("commit", "-qm", message)
        return self.git("rev-parse", "HEAD")


def _config(*, max_parts: int = 4, threshold: int = 1) -> str:
    return (
        "review:\n"
        "  splitReview:\n"
        "    mode: shadow\n"
        f"    maxParts: {max_parts}\n"
        "    threshold:\n"
        f"      hunks: {threshold}\n"
    )


def _table_repo(tmp_path: Path, table_text: str, *, max_parts: int = 4) -> tuple[_Repo, str]:
    repo = _Repo(tmp_path)
    repo.write(".mergecraft/config.yaml", _config(max_parts=max_parts))
    repo.write(".mergecraft/split-sizing.json", table_text)
    repo.write("README.md", "base\n")
    base = repo.commit("base")
    return repo, base


def _repo_with_table_for_diff(
    tmp_path: Path,
    *,
    base_files: dict[str, str],
    head_files: dict[str, str],
    make_table: Callable[[str], str],
    max_parts: int = 4,
) -> tuple[_Repo, str, str, str]:
    repo = _Repo(tmp_path)
    repo.write(".mergecraft/config.yaml", _config(max_parts=max_parts))
    repo.write("README.md", "base\n")
    for relative, text in base_files.items():
        repo.write(relative, text)
    first_base = repo.commit("base")
    repo.git("switch", "-qc", "head")
    for relative, text in head_files.items():
        repo.write(relative, text)
    repo.commit("head")
    diff_text = repo.git("diff", first_base, "HEAD")
    repo.git("switch", "base")
    repo.write(".mergecraft/split-sizing.json", make_table(diff_text))
    base = repo.commit("table")
    repo.git("switch", "head")
    repo.git("rebase", "-q", base)
    head = repo.git("rev-parse", "HEAD")
    return repo, base, head, diff_text


def _resolve_row(base: str, *, binding: dict[str, str] | None = None) -> Any:
    resolver = getattr(split_review, "resolve_sizing_row", None)
    assert callable(resolver), "split_review.resolve_sizing_row is not implemented"
    policy = split_review._split_policy(base)
    resolution = resolver(base=base, binding=binding or _BINDING, policy=policy)
    assert hasattr(resolution, "result"), "resolve_sizing_row must return a result object"
    assert hasattr(resolution, "reason"), "resolve_sizing_row must expose a reason"
    return resolution


def _entries(diff_text: str) -> tuple[Any, ...]:
    entries = parse_diff_toc(diff_text)
    assert entries, "synthetic diff must have at least one file"
    return entries


def _groups_parts(diff_text: str, counts: list[int]) -> list[dict[str, Any]]:
    entries = _entries(diff_text)
    parts: list[dict[str, Any]] = []
    offset = 0
    for number, count in enumerate(counts, start=1):
        chunk = entries[offset : offset + count]
        if not chunk:
            msg = f"layout {counts!r} does not cover the diff"
            raise ValueError(msg)
        first = chunk[0].diff_start
        last = chunk[-1].diff_end
        parts.append(
            {
                "part": number,
                "first_line": first,
                "last_line": last,
                "ranges": [[first, last]],
                "rows": [],
            }
        )
        offset += count
    assert offset == len(entries), f"layout {counts!r} does not cover the diff"
    return parts


def _layout_dims(diff_text: str, counts: list[int]) -> tuple[int, int]:
    entries = _entries(diff_text)
    offset = 0
    max_hunks = 0
    max_lines = 0
    for count in counts:
        chunk = entries[offset : offset + count]
        if not chunk:
            msg = f"layout {counts!r} does not cover the diff"
            raise ValueError(msg)
        max_hunks = max(max_hunks, count)
        max_lines = max(max_lines, sum(entry.diff_end - entry.diff_start + 1 for entry in chunk))
        offset += count
    assert offset == len(entries)
    return max_hunks, max_lines


def _layout_cutter(
    layouts: dict[int, list[int]], calls: list[int] | None = None
) -> Callable[..., list[dict[str, Any]]]:
    def cutter(
        diff_text: str, requested: int, *, carried: frozenset[str] = frozenset()
    ) -> list[dict[str, Any]]:
        del carried
        if calls is not None:
            calls.append(requested)
        counts = layouts.get(requested, [len(_entries(diff_text))])
        return _groups_parts(diff_text, counts)

    return cutter


def _files(count: int) -> tuple[dict[str, str], dict[str, str]]:
    base = {f"src/f{number}.py": "old\n" for number in range(count)}
    head = {f"src/f{number}.py": "new\n" for number in range(count)}
    return base, head


# ── W1.1 measurement reducer ────────────────────────────────────────────────


def test_wilson_one_sided_lower_bound_frozen_vectors() -> None:
    module = _measure_module()
    lower = module.wilson_lower_bound
    assert float(lower(180, 200)) == pytest.approx(0.8595933738, abs=1e-9)
    assert float(lower(186, 200)) == pytest.approx(0.8942300785, abs=1e-9)
    assert float(lower(187, 200)) == pytest.approx(0.9001271054, abs=1e-9)
    assert float(lower(190, 200)) == pytest.approx(0.9181081671, abs=1e-9)
    assert float(lower(199, 199)) == pytest.approx(0.9865866678, abs=1e-9)
    assert float(lower(200, 200)) == pytest.approx(0.9866528393, abs=1e-9)
    assert float(lower(186, 200)) < 0.90
    assert float(lower(187, 200)) >= 0.90
    rejected = module.measure(_dataset(_many_runs(200, completed=186)), date=_DATE)
    accepted = module.measure(_dataset(_many_runs(200, completed=187)), date=_DATE)
    assert rejected["table"]["rows"] == []
    assert len(accepted["table"]["rows"]) == 1
    assert accepted["table"]["rows"][0]["completed_parts"] == 187


def test_measure_rejects_199_observations() -> None:
    module = _measure_module()
    result = module.measure(_dataset(_many_runs(199)), date=_DATE)
    assert result["table"]["rows"] == []
    assert result["counts"]["eligible"] == 199


def test_measure_rejects_200_parts_below_lower_bound() -> None:
    module = _measure_module()
    result = module.measure(_dataset(_many_runs(200, completed=180)), date=_DATE)
    assert result["table"]["rows"] == []
    assert result["counts"]["eligible"] == 200
    assert result["counts"]["completed"] == 180


def test_measure_accepts_qualifying_cohort_with_row_provenance() -> None:
    module = _measure_module()
    dataset = _dataset(_many_runs(200, completed=190))
    result = module.measure(dataset, date=_DATE)
    rows = result["table"]["rows"]
    assert len(rows) == 1
    row = rows[0]
    assert row["model"] == _BINDING["model"]
    assert row["harness"] == _BINDING["harness"]
    assert row["harness_version"] == _BINDING["harness_version"]
    assert row["action_image"] == _BINDING["action_image"]
    assert row["coverage_implementation"] == _BINDING["coverage_implementation"]
    assert row["max_part_hunks"] == 10
    assert row["max_part_diff_lines"] == 100
    assert row["measured_parts"] == 200
    assert row["completed_parts"] == 190
    assert row["lower_bound"] == pytest.approx(0.9181081671, abs=1e-9)
    assert row["method"] == _METHOD
    assert row["date"] == _DATE
    assert result["table"]["kind"] == _TABLE_KIND
    assert result["table"]["method"] == _METHOD
    assert result["table"]["minSamples"] == 200
    assert result["table"]["targetCompletion"] == pytest.approx(0.9)


def test_measure_counts_completed_objection_as_completed() -> None:
    module = _measure_module()
    runs = _many_runs(200)
    runs[0]["records"][0] = {
        **runs[0]["records"][0],
        "record": _part_record(1, "objection"),
    }
    result = module.measure(_dataset(runs), date=_DATE)
    assert result["counts"]["completed"] == 200
    assert result["table"]["rows"][0]["completed_parts"] == 200


def test_measure_counts_budget_exhaustion_as_unfinished() -> None:
    module = _measure_module()
    runs = _many_runs(200)
    runs[0]["records"][0] = {
        **runs[0]["records"][0],
        "record": _part_record(1, "budget"),
    }
    result = module.measure(_dataset(runs), date=_DATE)
    assert result["counts"]["eligible"] == 200
    assert result["counts"]["completed"] == 199
    assert result["counts"]["unfinished"] == 1
    assert result["table"]["rows"][0]["completed_parts"] == 199


def test_measure_rejects_unfinished_reviews_against_completion() -> None:
    module = _measure_module()
    runs = _many_runs(200, completed=180)
    result = module.measure(_dataset(runs), date=_DATE)
    assert result["counts"]["unfinished"] == 20
    assert result["table"]["rows"] == []


def test_measure_deduplicates_attempts_by_evidence_identity() -> None:
    module = _measure_module()
    runs = _many_runs(200)
    duplicate = json.loads(json.dumps(runs[0]["records"][0]))
    duplicate["attempt"] = 2
    runs[0]["records"].append(duplicate)
    result = module.measure(_dataset(runs), date=_DATE)
    assert result["counts"]["duplicates"] == 1
    assert result["counts"]["eligible"] == 200
    assert result["table"]["rows"][0]["measured_parts"] == 200


def test_measure_duplicate_does_not_supply_the_200th_observation() -> None:
    module = _measure_module()
    runs = _many_runs(199)
    duplicate = json.loads(json.dumps(runs[0]["records"][0]))
    duplicate["attempt"] = 2
    runs[0]["records"].append(duplicate)
    result = module.measure(_dataset(runs), date=_DATE)
    assert result["counts"]["duplicates"] == 1
    assert result["counts"]["eligible"] == 199
    assert result["table"]["rows"] == []


def test_measure_rejects_conflicting_duplicate_plan_and_superseded_metadata() -> None:
    module = _measure_module()
    runs = _many_runs(200)
    original = runs[0]["records"][0]
    for field in ("plan", "superseded"):
        twin = _run(0, ["complete", "complete"], evidence_prefix="twin")
        twin["records"][0] = json.loads(json.dumps(original))
        if field == "plan":
            twin["plan"] = {**twin["plan"], "added_lines_total": 2}
        else:
            twin["superseded"] = True
        for ordered in ([twin, *runs], [*runs, twin]):
            with pytest.raises(ValueError, match="conflict"):
                module.measure(_dataset(ordered), date=_DATE)


def test_measure_rejects_run_wrapper_claiming_a_new_head_around_an_old_plan() -> None:
    module = _measure_module()
    current = _many_runs(200, head=_HEAD_B, evidence_prefix="current")
    stale = _run(900, ["complete", "complete"], head=_HEAD_B, evidence_prefix="stale")
    stale["plan"]["head_sha"] = _HEAD_A
    stale["records"][0]["record"] = _part_record(1, "complete", head=_HEAD_A)
    stale["records"][1]["record"] = _part_record(2, "complete", head=_HEAD_A)
    for ordered in ([*current, stale], [stale, *current]):
        with pytest.raises(ValueError, match="head"):
            module.measure(_dataset(ordered, current_heads={"o/r#1": _HEAD_B}), date=_DATE)


@pytest.mark.parametrize("flag", ["false", "true", 1, 0])
def test_measure_rejects_non_boolean_superseded_flag(flag: object) -> None:
    module = _measure_module()
    runs = _many_runs(200)
    runs[0]["superseded"] = flag
    with pytest.raises(ValueError, match="superseded"):
        module.measure(_dataset(runs), date=_DATE)


def test_measure_relabeled_duplicate_attempt_does_not_inflate_sample() -> None:
    module = _measure_module()
    runs = _many_runs(200)
    relabeled = json.loads(json.dumps(runs[0]["records"][0]))
    relabeled["evidence_id"] = "relabeled-copy-of-attempt"
    runs[0]["records"].append(relabeled)
    result = module.measure(_dataset(runs), date=_DATE)
    assert result["counts"]["duplicates"] == 1
    assert result["counts"]["eligible"] == 200
    assert result["table"]["rows"][0]["measured_parts"] == 200


def test_measure_relabeled_duplicate_cannot_supply_the_200th_observation() -> None:
    module = _measure_module()
    runs = _many_runs(199)
    relabeled = json.loads(json.dumps(runs[0]["records"][0]))
    relabeled["evidence_id"] = "relabeled-copy-of-attempt"
    runs[0]["records"].append(relabeled)
    result = module.measure(_dataset(runs), date=_DATE)
    assert result["counts"]["duplicates"] == 1
    assert result["counts"]["eligible"] == 199
    assert result["table"]["rows"] == []


def test_measure_accepts_a_zero_hunk_part_observation() -> None:
    module = _measure_module()
    runs = _many_runs(200)
    runs[0]["records"][0]["hunks"] = 0
    result = module.measure(_dataset(runs), date=_DATE)
    assert result["counts"]["eligible"] == 200
    assert result["counts"]["completed"] == 200
    assert len(result["table"]["rows"]) == 1
    assert result["table"]["rows"][0]["measured_parts"] == 200


def test_measure_malformed_plan_part_rows_raise_measurement_error() -> None:
    module = _measure_module()
    for malformed in ("missing", "bad-row"):
        runs = _many_runs(2)
        if malformed == "missing":
            runs[0]["plan"]["parts"][0].pop("rows")
        else:
            runs[0]["plan"]["parts"][0]["rows"] = [["a.py", "not-an-int", 1]]
        with pytest.raises(ValueError, match="plan"):
            module.measure(_dataset(runs), date=_DATE)


def test_measure_normalizes_binding_whitespace_like_the_table_reader() -> None:
    module = _measure_module()
    binding = {**_BINDING, "coverage_implementation": "mergecraft   coverage-v1"}
    runs = _many_runs(200, binding=binding)
    result = module.measure(_dataset(runs), date=_DATE)
    rows = result["table"]["rows"]
    assert len(rows) == 1
    assert rows[0]["coverage_implementation"] == "mergecraft coverage-v1"


def test_measure_malformed_plan_raises_measurement_error() -> None:
    module = _measure_module()
    runs = _many_runs(2)
    runs[0]["plan"] = {"head_sha": _HEAD_A}
    with pytest.raises(ValueError, match="plan"):
        module.measure(_dataset(runs), date=_DATE)


def test_measure_packet_head_must_match_the_plan_head_for_completion() -> None:
    module = _measure_module()
    runs = _many_runs(200)
    for run in runs[-10:]:
        for record in run["records"]:
            record["record"] = _part_record(record["part"], "complete", head=_HEAD_B)
    result = module.measure(_dataset(runs), date=_DATE)
    assert result["counts"]["eligible"] == 200
    assert result["counts"]["completed"] == 180
    assert result["counts"]["unfinished"] == 20
    assert result["table"]["rows"] == []


def test_measure_duplicate_incomplete_attempt_still_counts_against_completion() -> None:
    module = _measure_module()
    runs = _many_runs(200, completed=180)
    duplicate = json.loads(json.dumps(runs[-1]["records"][0]))
    duplicate["attempt"] = 2
    runs[-1]["records"].append(duplicate)
    result = module.measure(_dataset(runs), date=_DATE)
    assert result["counts"]["duplicates"] == 1
    assert result["counts"]["eligible"] == 200
    assert result["counts"]["completed"] == 180
    assert result["counts"]["unfinished"] == 20
    assert result["table"]["rows"] == []


def test_measure_conflicting_duplicate_evidence_is_rejected_deterministically() -> None:
    module = _measure_module()
    runs = _many_runs(200)
    conflicting = _run(999, ["objection", "complete"], evidence_prefix="conflict")
    duplicate_id = runs[0]["records"][0]["evidence_id"]
    conflicting["records"][0]["evidence_id"] = duplicate_id
    messages: list[str] = []
    for data in (
        _dataset([conflicting, *runs]),
        _dataset([*runs, conflicting]),
    ):
        with pytest.raises(ValueError, match="conflict") as caught:
            module.measure(data, date=_DATE)
        messages.append(str(caught.value).replace("run-999", "<conflict>"))
    assert messages[0] == messages[1]


def test_measure_excludes_provider_outage_with_separate_count() -> None:
    module = _measure_module()
    runs = _many_runs(200)
    for number in range(4):
        runs.append(
            _run(
                900 + number,
                ["provider", "provider"],
                evidence_prefix=f"outage-{number}",
            )
        )
    result = module.measure(_dataset(runs), date=_DATE)
    assert result["counts"]["infrastructure"] == 8
    assert result["counts"]["eligible"] == 200
    assert result["table"]["rows"][0]["measured_parts"] == 200


def test_measure_excludes_superseded_head_with_separate_count() -> None:
    module = _measure_module()
    current = _many_runs(200, head=_HEAD_B, evidence_prefix="current")
    old = _many_runs(20, head=_HEAD_A, superseded=True, evidence_prefix="old")
    result = module.measure(
        _dataset([*old, *current], current_heads={"o/r#1": _HEAD_B}), date=_DATE
    )
    assert result["counts"]["superseded"] == 20
    assert result["counts"]["eligible"] == 200
    assert len(result["table"]["rows"]) == 1
    assert result["table"]["rows"][0]["measured_parts"] == 200


def test_measure_superseded_head_cannot_supply_the_200th_observation() -> None:
    module = _measure_module()
    current = _many_runs(199, head=_HEAD_B, evidence_prefix="current")
    old = _run(999, ["complete", "complete"], head=_HEAD_A, superseded=True)
    result = module.measure(_dataset([*current, old], current_heads={"o/r#1": _HEAD_B}), date=_DATE)
    assert result["counts"]["superseded"] == 2
    assert result["counts"]["eligible"] == 199
    assert result["table"]["rows"] == []


def test_measure_excludes_fallback_and_advisory_runs() -> None:
    module = _measure_module()
    eligible = _many_runs(200, evidence_prefix="manual")
    fallback = _run(
        900,
        ["complete", "complete"],
        run_kind="fallback",
        evidence_prefix="fallback",
    )
    advisory = _run(
        901,
        ["complete", "complete"],
        run_kind="advisory",
        evidence_prefix="advisory",
    )
    result = module.measure(_dataset([*eligible, fallback, advisory]), date=_DATE)
    assert result["counts"]["fallback"] == 2
    assert result["counts"]["advisory"] == 2
    assert result["counts"]["eligible"] == 200
    assert result["table"]["rows"][0]["measured_parts"] == 200


def test_measure_groups_by_exact_binding_and_picks_largest_qualifying_pair() -> None:
    module = _measure_module()
    other_binding = {**_BINDING, "model": "opencode-go/other-model"}
    mixed = _many_runs(200, evidence_prefix="mixed")
    for run in mixed[50:]:
        for record in run["records"]:
            record["hunks"] = 5
            record["diff_lines"] = 200
    shadow = _many_runs(
        200,
        run_kind="shadow",
        binding=other_binding,
        hunks=20,
        diff_lines=200,
        evidence_prefix="shadow",
    )
    result = module.measure(_dataset([*mixed, *shadow]), date=_DATE)
    rows = result["table"]["rows"]
    assert len(rows) == 2
    assert rows[0]["model"] == _BINDING["model"]
    assert rows[1]["model"] == other_binding["model"]
    assert rows[0]["max_part_hunks"] == 10
    assert rows[0]["max_part_diff_lines"] == 200
    assert rows[0]["measured_parts"] == 200
    assert rows[1]["max_part_hunks"] == 20
    assert rows[1]["max_part_diff_lines"] == 200
    assert rows[1]["measured_parts"] == 200
    again = module.measure(_dataset([*mixed, *shadow]), date=_DATE)
    assert again["table"]["rows"] == rows


def test_measure_shadow_estimates_alone_supply_no_observations() -> None:
    module = _measure_module()
    shadow_estimates = {
        "schemaVersion": 1,
        "kind": "mergecraft-split-sizing-input",
        "runs": [
            {
                "run_id": "1",
                "change_id": "o/r#1",
                "head_sha": _HEAD_A,
                "run_kind": "shadow",
                "binding": dict(_BINDING),
                "candidate_partitions": [
                    {
                        "part_count": 2,
                        "max_part_hunks": 10,
                        "max_part_diff_lines": 100,
                    }
                ],
                "records": [],
            }
        ],
    }
    result = module.measure(shadow_estimates, date=_DATE)
    assert result["counts"]["eligible"] == 0
    assert result["table"]["rows"] == []


# ── W1.2 apply the table to actual cuts ─────────────────────────────────────


def test_sizing_requires_exact_identity_for_every_binding_field(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    resolutions: list[Any] = []
    for index, (field, value) in enumerate(
        [
            ("model", "opencode-go/other-model"),
            ("harness", "codex"),
            ("harness_version", "9.9.9"),
            ("action_image", "sha256:" + "9" * 64),
            ("coverage_implementation", "mergecraft-coverage-v2"),
        ]
    ):
        path = tmp_path / f"case-{index}"
        path.mkdir()
        monkeypatch.chdir(path)
        row = _row(**{field: value})
        _repo, base = _table_repo(path, json.dumps(_table([row])))
        resolution = _resolve_row(base)
        resolutions.append((field, resolution))
    problems = [
        (
            field,
            resolution.result is not None,
            not resolution.reason,
            "sizing" not in str(resolution.reason).lower(),
            "binding" not in str(resolution.reason).lower(),
        )
        for field, resolution in resolutions
    ]
    assert problems == [(f, False, False, False, False) for f, _ in resolutions]


@pytest.mark.parametrize(
    "table_text",
    [
        "{not json",
        json.dumps({"schemaVersion": 1}),
        json.dumps(_table([{k: v for k, v in _row().items() if k != "max_part_hunks"}])),
        json.dumps(_table([_row(lower_bound=0.99)])),
        json.dumps(_table([_row(method="normal-approx")])),
        json.dumps(_table([_row(completed_parts=201, measured_parts=200)])),
        json.dumps(_table([_row(date="not-a-date")])),
        json.dumps(_table([_row(max_part_hunks=0)])),
        json.dumps({**_table([]), "method": "normal-approx"}),
        json.dumps({**_table([]), "targetCompletion": 10**400}),
        json.dumps(_table([_row(lower_bound=10**400)])),
        json.dumps(_table([{**_row(), "cost_per_part_usd": 10**400}])),
        json.dumps({**_table([]), "schemaVersion": 1.0}),
        json.dumps({**_table([]), "minSamples": 200.0}),
        json.dumps(_table([_row(measured_parts=10**400)])),
    ],
    ids=[
        "invalid-json",
        "missing-fields",
        "missing-row-field",
        "tampered-bound",
        "wrong-method",
        "counts-inconsistent",
        "invalid-date",
        "zero-hunks",
        "wrong-table-method",
        "overflow-target",
        "overflow-bound",
        "overflow-cost",
        "float-schema-version",
        "float-min-samples",
        "overflow-measured-parts",
    ],
)
def test_malformed_sizing_table_returns_no_row_with_explicit_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, table_text: str
) -> None:
    monkeypatch.chdir(tmp_path)
    _repo, base = _table_repo(tmp_path, table_text)
    resolution = _resolve_row(base)
    assert resolution.result is None
    assert resolution.reason
    lowered = resolution.reason.lower()
    assert "sizing" in lowered
    assert "invalid" in lowered


def test_unknown_binding_returns_explicit_no_plan_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    _repo, base = _table_repo(tmp_path, json.dumps(_table([])))
    resolution = _resolve_row(base)
    assert resolution.result is None
    assert resolution.reason
    assert "binding" in resolution.reason.lower()
    assert "sizing" in resolution.reason.lower()


def test_exact_limit_is_accepted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    base_files, head_files = _files(6)
    layouts = {2: [3, 3], 3: [2, 2, 2]}
    dims: dict[str, tuple[int, int]] = {}

    def make_table(diff_text: str) -> str:
        dims["2"] = _layout_dims(diff_text, [3, 3])
        return json.dumps(
            _table(
                [
                    _row(
                        max_part_hunks=dims["2"][0],
                        max_part_diff_lines=dims["2"][1],
                    )
                ]
            )
        )

    _repo, base, _head, diff_text = _repo_with_table_for_diff(
        tmp_path,
        base_files=base_files,
        head_files=head_files,
        make_table=make_table,
        max_parts=2,
    )
    resolution = _resolve_row(base)
    assert resolution.result is not None, resolution.reason
    assert resolution.result.max_part_hunks == dims["2"][0]
    assert resolution.result.max_part_diff_lines == dims["2"][1]
    result = split_review.build_shadow_plan(
        repo="acme/demo",
        pr=7,
        base=base,
        head=_head,
        binding=_BINDING,
        sizing=resolution.result,
        cutter=_layout_cutter({2: layouts[2]}),
    )
    assert result["status"] == "planned", result["reasons"]
    assert result["runnable_plan"]["part_count"] == 2
    assert result["candidate_partitions"][0]["max_part_hunks"] == dims["2"][0]
    assert result["candidate_partitions"][0]["max_part_diff_lines"] == dims["2"][1]
    assert parse_diff_toc(diff_text)


def test_line_only_overflow_needs_the_next_part_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    base_files, head_files = _files(6)
    dims: dict[str, tuple[int, int]] = {}

    def make_table(diff_text: str) -> str:
        dims["2"] = _layout_dims(diff_text, [3, 3])
        dims["3"] = _layout_dims(diff_text, [2, 2, 2])
        assert dims["2"][1] > dims["3"][1]
        return json.dumps(
            _table(
                [
                    _row(
                        max_part_hunks=dims["2"][0],
                        max_part_diff_lines=dims["3"][1],
                    )
                ]
            )
        )

    _repo, base, head, _diff = _repo_with_table_for_diff(
        tmp_path,
        base_files=base_files,
        head_files=head_files,
        make_table=make_table,
        max_parts=3,
    )
    resolution = _resolve_row(base)
    assert resolution.result is not None, resolution.reason
    result = split_review.build_shadow_plan(
        repo="acme/demo",
        pr=7,
        base=base,
        head=head,
        binding=_BINDING,
        sizing=resolution.result,
        cutter=_layout_cutter({2: [3, 3], 3: [2, 2, 2]}),
    )
    assert result["status"] == "planned", result["reasons"]
    assert result["runnable_plan"]["part_count"] == 3
    two = next(entry for entry in result["candidate_partitions"] if entry["part_count"] == 2)
    assert two["max_part_hunks"] <= resolution.result.max_part_hunks
    assert two["max_part_diff_lines"] > resolution.result.max_part_diff_lines


def test_uneven_cuts_pick_the_first_feasible_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    base_files, head_files = _files(6)
    calls: list[int] = []

    def make_table(diff_text: str) -> str:
        dims = _layout_dims(diff_text, [2, 2, 2])
        return json.dumps(
            _table(
                [
                    _row(
                        max_part_hunks=dims[0],
                        max_part_diff_lines=dims[1],
                    )
                ]
            )
        )

    _repo, base, head, _diff = _repo_with_table_for_diff(
        tmp_path,
        base_files=base_files,
        head_files=head_files,
        make_table=make_table,
        max_parts=3,
    )
    resolution = _resolve_row(base)
    assert resolution.result is not None, resolution.reason
    result = split_review.build_shadow_plan(
        repo="acme/demo",
        pr=7,
        base=base,
        head=head,
        binding=_BINDING,
        sizing=resolution.result,
        cutter=_layout_cutter({2: [5, 1], 3: [2, 2, 2]}, calls),
    )
    assert result["status"] == "planned", result["reasons"]
    assert result["runnable_plan"]["part_count"] == 3
    assert calls == [2, 3]


def test_oversized_indivisible_hunk_returns_no_plan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    base_files = {
        "src/big.py": "".join(f"line {number}\n" for number in range(300)),
        "src/small.py": "old\n",
    }
    head_files = {"src/big.py": "replacement\n", "src/small.py": "new\n"}

    def make_table(_diff: str) -> str:
        return json.dumps(_table([_row(max_part_hunks=1, max_part_diff_lines=50)]))

    _repo, base, head, _diff = _repo_with_table_for_diff(
        tmp_path,
        base_files=base_files,
        head_files=head_files,
        make_table=make_table,
        max_parts=3,
    )
    resolution = _resolve_row(base)
    assert resolution.result is not None, resolution.reason
    result = split_review.build_shadow_plan(
        repo="acme/demo",
        pr=7,
        base=base,
        head=head,
        binding=_BINDING,
        sizing=resolution.result,
    )
    assert result["status"] == "no_valid_plan"
    assert result["runnable_plan"] is None
    assert result["reasons"]
    assert any("hunk" in reason.lower() or "fits" in reason.lower() for reason in result["reasons"])


def test_maxparts_exhaustion_tries_two_through_maxparts_and_explains(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    base_files, head_files = _files(6)
    built: dict[str, Any] = {}
    calls: list[int] = []

    def make_table(diff_text: str) -> str:
        built["diff"] = diff_text
        return json.dumps(_table([_row(max_part_hunks=1, max_part_diff_lines=1)]))

    _repo, base, head, _diff = _repo_with_table_for_diff(
        tmp_path,
        base_files=base_files,
        head_files=head_files,
        make_table=make_table,
        max_parts=4,
    )
    resolution = _resolve_row(base)
    assert resolution.result is not None, resolution.reason
    result = split_review.build_shadow_plan(
        repo="acme/demo",
        pr=7,
        base=base,
        head=head,
        binding=_BINDING,
        sizing=resolution.result,
        cutter=_layout_cutter(
            {2: [3, 3], 3: [2, 2, 2], 4: [2, 2, 1, 1]},
            calls,
        ),
    )
    assert calls == [2, 3, 4]
    assert result["status"] == "no_valid_plan"
    assert result["runnable_plan"] is None
    assert any("maxParts" in reason for reason in result["reasons"])
    assert built["diff"]


def test_integration_slot_is_reserved_before_a_plan_is_runnable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    base_files, head_files = _files(6)

    def make_table(diff_text: str) -> str:
        dims = _layout_dims(diff_text, [3, 3])
        return json.dumps(
            _table(
                [
                    _row(
                        max_part_hunks=dims[0],
                        max_part_diff_lines=dims[1],
                    )
                ]
            )
        )

    _repo, base, head, _diff = _repo_with_table_for_diff(
        tmp_path,
        base_files=base_files,
        head_files=head_files,
        make_table=make_table,
        max_parts=2,
    )
    resolution = _resolve_row(base)
    assert resolution.result is not None, resolution.reason
    result = split_review.build_shadow_plan(
        repo="acme/demo",
        pr=7,
        base=base,
        head=head,
        binding=_BINDING,
        sizing=resolution.result,
        cutter=_layout_cutter({2: [3, 3]}),
    )
    assert result["status"] == "planned"
    assert result["runnable_plan"]["estimated_runs"] == 3


def test_no_plan_keeps_one_ordinary_review_on_the_workflow() -> None:
    doc = load_workflow("mergecraft.yml")
    steps = job(doc, "review")["steps"]
    starts = [
        step
        for step in steps
        if isinstance(step, dict)
        and isinstance(step.get("uses"), str)
        and step["uses"].startswith("alexhawat/mergeCraft@")
    ]
    assert len(starts) == 1
    split_plan = job(doc, "split-plan")
    condition = " ".join(str(split_plan.get("if", "")).split())
    assert "inputs.split_parts" in condition or "inputs.split_parts" in json.dumps(split_plan)
    assert split_plan["needs"] == "changes"


def test_shipped_sizing_table_is_valid(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    path = Path(__file__).resolve().parents[2] / ".mergecraft" / "split-sizing.json"
    assert path.is_file(), "committed .mergecraft/split-sizing.json is missing"
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["schemaVersion"] == 1
    assert data["kind"] == _TABLE_KIND
    assert data["method"] == _METHOD
    assert data["minSamples"] == 200
    assert data["targetCompletion"] == pytest.approx(0.9)
    assert isinstance(data["rows"], list)
    validator: Any = getattr(split_review, "validate_sizing_table", None)
    assert callable(validator), "split_review.validate_sizing_table is not implemented"
    validated = validator(data)
    assert validated["rows"] == data["rows"]
    _repo, base = _table_repo(tmp_path, path.read_text(encoding="utf-8"))
    resolution = _resolve_row(base)
    matching = any(all(row[field] == _BINDING[field] for field in _BINDING) for row in data["rows"])
    assert (resolution.result is not None) == matching
    assert matching or (bool(resolution.reason) and "sizing" in str(resolution.reason).lower())


def test_sizing_docs_regeneration_and_recovery() -> None:  # honesty: allow text-only docs contract
    path = Path(__file__).resolve().parents[2] / "docs" / "workflows.md"
    text = " ".join(path.read_text(encoding="utf-8").lower().split())
    assert "measure_split_sizing.py" in text
    assert "recalibrat" in text
    assert "changed binding" in text or "binding changes" in text or "different binding" in text
    assert "empty" in text
