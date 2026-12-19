"""A split review approves only what its parts approved and read between them.

``scripts/split_review.py`` cuts the reviewer's diff into parts and combines their
evidence packets into the verdict behind the required ``mergecraft review`` check. The
packets here are built with the product's own coverage accounting, so a change in how
reads are counted breaks these tests instead of the gate.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from itertools import pairwise
from typing import TYPE_CHECKING, Any

import pytest

from mergecraft.evidence.coverage import account_coverage, coverage_summary_line, coverage_universe
from mergecraft.evidence.diff_coverage import compute_diff_coverage, parse_diff_toc
from mergecraft.evidence.trajectory import ToolCallRecord
from scripts import split_review
from tests.ci.workflow_support import REPO_ROOT, job, load_workflow, workflow_on

if TYPE_CHECKING:
    from pathlib import Path

_HEAD = "a" * 40
_OTHER = "b" * 40
_DIFF_PATH = "/work/pr.diff"
_SCRIPT = REPO_ROOT / "scripts" / "split_review.py"
_WORKFLOW = "mergecraft.yml"


def _added(path: str, count: int, *, start: int = 1) -> str:
    body = "".join(f"+line {number}\n" for number in range(count))
    return (
        f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"
        f"@@ -{start - 1 or 0},0 +{start},{count} @@\n{body}"
    )


_DELETED_FILE = (
    "diff --git a/gone.py b/gone.py\ndeleted file mode 100644\n--- a/gone.py\n+++ /dev/null\n"
    "@@ -1,3 +0,0 @@\n-one\n-two\n-three\n"
)
# A context-only tail and a removed line that looks like a hunk header.
_MIXED = (
    "diff --git a/mix.py b/mix.py\n--- a/mix.py\n+++ b/mix.py\n"
    "@@ -1,3 +1,3 @@\n keep\n-old\n+new\n keep\n"
    "@@ -10,3 +10,2 @@\n keep\n-@@ -1,1 +1,1 @@\n keep\n"
)
_DIFF = _added("a.py", 60) + _DELETED_FILE + _MIXED + _added("b.py", 200) + _added("c.py", 30)


def _plan(diff: str = _DIFF, parts: int = 4) -> dict[str, Any]:
    return {
        "head_sha": _HEAD,
        "hunks_total": len(coverage_universe(diff)),
        "added_lines_total": sum(entry.line_count for entry in parse_diff_toc(diff)),
        "ignored_paths": [],
        "parts": split_review.plan_parts(diff, parts),
    }


def _record(part: dict[str, Any], *, first: int | None = None, last: int | None = None) -> Any:
    """Return what a run records after reading diff lines ``first``..``last``."""
    span = (first or int(part["first_line"]), last or int(part["last_line"]))
    read = ToolCallRecord(
        sequence=1,
        tool="read",
        signature="read:1",
        intent="read",
        ok=True,
        paths=[],
        diff_read_path=_DIFF_PATH,
        diff_read=span,
    )
    seen = compute_diff_coverage(_DIFF, [read], diff_path=_DIFF_PATH)
    coverage = account_coverage(
        authoritative_diff=_DIFF,
        covered_lines={
            file.path: [(item.start, item.end) for item in file.covered] for file in seen.files
        },
        section_read_paths={file.path for file in seen.files if file.section_read},
        reads_observed=seen.observed,
        added_lines=(seen.covered_lines, seen.total_lines),
    )
    reason = coverage_summary_line(coverage, on_incomplete="inconclusive")
    return {
        "part": part["part"],
        "outcome": "failure",
        "result": json.dumps(
            {"outcome": "inconclusive", "error": {"code": "x", "message": reason}}
        ),
        "packet": {
            "change_id": "o/r#1",
            "reviewed_head_sha": _HEAD,
            "agent_terminal_verdict": "approve",
            "decision": {"verdict": "neutral"},
            "triage": {"tier": "full"},
            "findings": [],
            "coverage": coverage.model_dump(mode="json"),
        },
    }


def _records(plan: dict[str, Any]) -> dict[int, Any]:
    return {part["part"]: _record(part) for part in plan["parts"]}


def _verdict(plan: dict[str, Any], records: dict[int, Any]) -> tuple[str, str]:
    verdict, reasons = split_review.combine(plan, records, parts_result="success")
    return verdict, "\n".join(reasons)


def test_the_parts_cover_every_diff_line_once_and_every_changed_line() -> None:
    plan = _plan()
    parts = plan["parts"]
    assert len(parts) == 4
    assert parts[0]["first_line"] == 1
    assert parts[-1]["last_line"] == len(_DIFF.splitlines())
    gaps = [after["first_line"] - before["last_line"] for before, after in pairwise(parts)]
    assert gaps == [1, 1, 1]
    planned = {
        (path, line)
        for part in parts
        for path, start, end in part["rows"]
        for line in range(start, end + 1)
    }
    added = {(entry.path, line) for entry in parse_diff_toc(_DIFF) for _, line in entry.line_map}
    assert added <= planned
    unassigned = [
        hunk
        for hunk in coverage_universe(_DIFF)
        if not any(
            (hunk.path, line) in planned for line in range(hunk.start_line, hunk.end_line + 1)
        )
    ]
    assert unassigned == []


def test_parts_are_balanced_and_prefer_file_boundaries() -> None:
    diff = "".join(_added(f"f{number}.py", 50) for number in range(8))
    starts = {entry.diff_start for entry in parse_diff_toc(diff)}
    parts = split_review.plan_parts(diff, 4)
    assert [part["first_line"] in starts for part in parts] == [True] * 4
    sizes = [part["last_line"] - part["first_line"] for part in parts]
    assert max(sizes) == min(sizes)


def test_every_part_reading_its_own_lines_is_an_approval() -> None:
    plan = _plan()
    records = _records(plan)
    assert all(not record["packet"]["coverage"]["complete"] for record in records.values())
    assert _verdict(plan, records) == ("success", "")


@pytest.mark.parametrize("part", [1, 2, 3, 4])
def test_one_unread_added_line_in_any_part_is_not_an_approval(part: int) -> None:
    plan = _plan()
    records = _records(plan)
    planned = plan["parts"][part - 1]
    final = max(
        line
        for entry in parse_diff_toc(_DIFF)
        for line, _ in entry.line_map
        if planned["first_line"] <= line <= planned["last_line"]
    )
    records[part] = _record(planned, last=final - 1)
    verdict, reasons = _verdict(plan, records)
    assert verdict == "neutral"
    assert f"part {part}: " in reasons
    assert "not read" in reasons


def test_an_unread_deletion_is_not_an_approval() -> None:
    plan = _plan()
    part = next(p for p in plan["parts"] if any(row[0] == "gone.py" for row in p["rows"]))
    records = _records(plan)
    rows = records[part["part"]]["packet"]["coverage"]["uncovered"]
    hunk = next(hunk for hunk in coverage_universe(_DIFF) if hunk.path == "gone.py")
    rows.append(
        {
            "path": "gone.py",
            "start_line": hunk.start_line,
            "end_line": hunk.end_line,
            "cause": "not_observed",
        }
    )
    verdict, reasons = _verdict(plan, records)
    assert verdict == "neutral"
    assert "gone.py" in reasons


def test_a_line_no_part_read_fails_even_when_the_plan_forgot_it() -> None:
    plan = _plan()
    records = _records(plan)
    last = plan["parts"][-1]
    records[last["part"]] = _record(last, last=last["last_line"] - 1)
    last["rows"] = []
    verdict, reasons = _verdict(plan, records)
    assert verdict == "neutral"
    assert "read by no part" in reasons


def _set(record: dict[str, Any], path: str, value: object) -> None:
    *parents, leaf = path.split(".")
    for key in parents:
        record = record[key]
    record[leaf] = value


@pytest.mark.parametrize(
    ("path", "value", "reason"),
    [
        ("packet.agent_terminal_verdict", "request_changes", "verdict is request_changes"),
        ("packet.agent_terminal_verdict", None, "verdict is None"),
        ("packet.decision", {"verdict": "failure"}, "decided failure"),
        ("packet.findings", [{"severity": "Major"}], "blocking finding"),
        ("packet.findings", [{"severity": "Critical"}], "blocking finding"),
        ("packet.reviewed_head_sha", _OTHER, f"reviewed {_OTHER}"),
        ("packet.triage", {"tier": "lite"}, "lite review"),
        ("packet.coverage.hunks_total", 3, "hunks_total=3"),
        ("packet.coverage.added_lines_total", None, "added_lines_total=None"),
        ("packet.coverage", None, "malformed"),
        ("packet.change_id", "o/r#2", "different pull requests"),
        ("packet", None, "no evidence packet"),
        ("part", 9, "no record"),
        ("result", "", "without a usable result"),
        (
            "result",
            json.dumps({"outcome": "infra_error", "error": {"message": "Coverage: 1/2 hunks"}}),
            "ended infra_error",
        ),
        (
            "result",
            json.dumps({"outcome": "inconclusive", "error": {"message": "token budget reached"}}),
            "token budget reached",
        ),
        ("outcome", "cancelled", None),
    ],
)
def test_anything_but_a_clean_approval_of_a_part_fails(
    path: str, value: object, reason: str | None
) -> None:
    plan = _plan()
    records = _records(plan)
    _set(records[2], path, value)
    if reason is None:
        records[2]["result"] = ""
        reason = "without a usable result"
    verdict, reasons = _verdict(plan, records)
    assert verdict == "neutral"
    assert reason in reasons


def test_a_minor_finding_does_not_block() -> None:
    plan = _plan()
    records = _records(plan)
    records[1]["packet"]["findings"] = [{"severity": "Minor"}]
    assert _verdict(plan, records) == ("success", "")


@pytest.mark.parametrize("result", ["failure", "cancelled", "skipped", ""])
def test_a_part_job_that_did_not_succeed_fails_the_verdict(result: str) -> None:
    plan = _plan()
    verdict, reasons = split_review.combine(plan, _records(plan), parts_result=result)
    assert verdict == "neutral"
    assert "did not all succeed" in reasons[0]


def test_a_missing_part_fails_the_verdict() -> None:
    plan = _plan()
    records = _records(plan)
    del records[3]
    assert _verdict(plan, records) == ("neutral", "part 3: no record of this part")


def _cli(*args: str, cwd: Path, env: dict[str, str] | None = None) -> Any:
    """Run the script the way the bare runner does: isolated, standard library only."""
    return subprocess.run(
        [sys.executable, "-I", str(_SCRIPT), *args],
        check=False,
        capture_output=True,
        text=True,
        cwd=cwd,
        env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), **(env or {})},
    )


def test_the_commands_record_check_and_combine_the_parts(tmp_path: Path) -> None:
    plan = _plan()
    (tmp_path / "split-plan.json").write_text(json.dumps(plan), encoding="utf-8")
    output = tmp_path / "output"
    codes: list[tuple[int, int, int]] = []
    for number, record in _records(plan).items():
        packet = tmp_path / "packet.json"
        packet.write_text(json.dumps(record["packet"]), encoding="utf-8")
        recorded = _cli(
            *("record", "--part", str(number), "--packet", str(packet)),
            *("--out", f"part-{number}.json"),
            cwd=tmp_path,
            env={"PART_OUTCOME": record["outcome"], "PART_RESULT": record["result"]},
        )
        check = ("check-part", "--plan", "split-plan.json", "--part", str(number))
        check = (*check, "--record", f"part-{number}.json", "--head")
        right, wrong = (_cli(*check, head, cwd=tmp_path) for head in (_HEAD, _OTHER))
        codes.append((recorded.returncode, right.returncode, wrong.returncode))
    assert codes == [(0, 0, 1)] * 4
    combine = ("verdict", "--plan", "split-plan.json", "--head", _HEAD, "--records", ".")
    env = {"GITHUB_OUTPUT": str(output)}
    done = _cli(*combine, "--parts-result", "success", cwd=tmp_path, env=env)
    assert done.returncode == 0, done.stdout + done.stderr
    assert output.read_text(encoding="utf-8") == (
        f"approval_verdict=success\napproval_head_sha={_HEAD}\n"
    )
    (tmp_path / "part-2.json").write_text("{", encoding="utf-8")
    output.unlink()
    done = _cli(*combine, "--parts-result", "success", cwd=tmp_path, env=env)
    assert done.returncode == 1
    assert "approval_verdict=neutral" in output.read_text(encoding="utf-8")


def test_the_plan_uses_the_pull_requests_own_diff_and_ignore_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def git(*args: str) -> str:
        identity = ("-c", "user.name=t", "-c", "user.email=t@example.com")
        return subprocess.run(
            ["git", *identity, *args], cwd=tmp_path, check=True, capture_output=True, text=True
        ).stdout.strip()

    git("init", "-q", "-b", "base")
    (tmp_path / "a.py").write_text("one\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "base")
    git("switch", "-qc", "head")
    (tmp_path / "a.py").write_text("".join(f"{n}\n" for n in range(80)), encoding="utf-8")
    (tmp_path / "uv.lock").write_text("locked\n" * 50, encoding="utf-8")
    git("add", "-A")
    git("commit", "-qm", "head")
    monkeypatch.chdir(tmp_path)
    plan = split_review.build_plan(base="base", head="HEAD", parts=2)
    assert plan["head_sha"] == git("rev-parse", "HEAD")
    assert plan["merge_base"] == git("rev-parse", "base")
    assert plan["ignored_paths"] == ["uv.lock"]
    assert plan["added_lines_total"] == 80
    assert len(plan["parts"]) == 2
    for parts in (0, 1, 21):
        with pytest.raises(split_review.SplitReviewError, match="between 2 and 20"):
            split_review.build_plan(base="base", head="HEAD", parts=parts)


# ── the workflow ─────────────────────────────────────────────────────────────


def _step(job_name: str, *, uses: str = "", name: str = "") -> dict[str, Any]:
    steps = job(load_workflow(_WORKFLOW), job_name)["steps"]
    found = [
        step
        for step in steps
        if (uses and str(step.get("uses", "")).startswith(uses))
        or (name and step.get("name") == name)
    ]
    assert len(found) == 1
    return found[0]


def test_a_split_run_replaces_the_usual_reviewers_and_never_runs_on_a_pull_request() -> None:
    doc = load_workflow(_WORKFLOW)
    assert workflow_on(doc)["workflow_dispatch"]["inputs"]["split_parts"]["default"] == ""
    assert "!inputs.split_parts &&" in job(doc, "review")["if"]
    plan_if = job(doc, "split-plan")["if"]
    assert "github.event_name == 'workflow_dispatch' && inputs.split_parts &&" in plan_if
    assert job(doc, "split-part")["needs"] == "split-plan"


def test_a_part_cannot_approve_by_itself() -> None:
    step = _step("split-part", uses="alexhawat/mergeCraft@")
    assert step["with"]["status_checks"] == "disabled"
    assert step["with"]["review_event"] == "comment"
    assert step["with"]["model_pin"] == "enabled"
    assert "checks" not in job(load_workflow(_WORKFLOW), "split-part")["permissions"]
    uploads = _step("split-part", uses="actions/upload-artifact@")
    assert not uploads["with"]["name"].startswith("mergecraft-evidence-")


def test_the_part_steps_use_the_pinned_action() -> None:
    pin = load_workflow(_WORKFLOW)["env"]["MERGECRAFT_ACTION_SHA"]
    assert _step("split-part", uses="alexhawat/mergeCraft@")["uses"].endswith(f"@{pin}")


def test_the_gate_judges_the_combined_verdict() -> None:
    gate = job(load_workflow(_WORKFLOW), "approval-gate")
    assert "split-verdict" in gate["needs"]
    assert "inputs.split_parts" in gate["if"]
    env = _step("approval-gate", name="Fail when a manual review would not approve")["env"]
    assert "needs.split-verdict.outputs.approval_verdict" in env["APPROVAL_VERDICT"]
    assert "needs.split-verdict.outputs.approval_head_sha" in env["REVIEWED_SHA"]


def test_the_part_prompt_names_its_lines_and_no_verdict(tmp_path: Path) -> None:
    output = tmp_path / "output"
    done = subprocess.run(
        ["bash", "-c", _step("split-part", name="Compose the part's prompt")["run"]],
        check=False,
        capture_output=True,
        text=True,
        env={
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "GITHUB_OUTPUT": str(output),
            "PR_NUMBER": "7",
            "BASE_REF": "main",
            "PART": "2",
            "TOTAL": "5",
            "FIRST": "101",
            "LAST": "202",
        },
    )
    assert done.returncode == 0, done.stderr
    text = output.read_text(encoding="utf-8")
    assert "part 2 of 5 of pull request #7" in text
    assert "lines 101 to 202 of the file at diffPath" in text
    assert "approved:true" not in text
