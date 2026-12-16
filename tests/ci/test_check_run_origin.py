"""Foreign failed workflow runs and check runs never block a pull request.

A workflow run is the repository's own when its path is under
``.github/workflows/`` and its event is not ``dynamic``; a check run is own
when its app is GitHub Actions and it belongs to an own run. Required contexts
come from ``GET /repos/{owner}/{repo}/rules/branches/{base}``. A failed run or
check that is neither own nor required becomes a ``check-run/foreign``
``Minor`` finding with ``introduced_by_pr="false"``; an own workflow, a
required context, and a rules-API failure keep today's classification.
"""

from __future__ import annotations

import io
import zipfile
from typing import TYPE_CHECKING, Any

import pytest

from mergecraft.agents.gates import blocking_findings
from mergecraft.ci.evidence import ci_evidence_findings
from mergecraft.ci.intelligence import run_ci_intelligence
from mergecraft.mcp.context import PayloadEvent, RepoIdentity, ResolvedPayload, ToolContext
from mergecraft.mcp.tool_state import init_tool_state, primary_repo_state
from mergecraft.modes import compute_modes
from mergecraft.scm.types import ListedItems
from mergecraft.utils.github import GitHubClient

if TYPE_CHECKING:
    from pathlib import Path

HEAD_SHA = "cafebabecafebabecafebabecafebabecafebabe"
BASE_SHA = "b4s3b4s3b4s3b4s3b4s3b4s3b4s3b4s3b4s3b4s3"

_FAILING_LOG = (
    "2026-10-01T10:00:00.0000000Z ##[group]Run make test\n"
    "2026-10-01T10:00:01.0000000Z FAILED tests/test_billing.py::test_total - AssertionError\n"
    "2026-10-01T10:00:02.0000000Z ##[error]Process completed with exit code 2.\n"
)


def _zip(log: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("1_job.txt", log)
    return buffer.getvalue()


class _OriginGitHub(GitHubClient):
    """Serves workflow runs, logs, check runs, and the branch rules listing."""

    def __init__(
        self,
        *,
        runs: list[dict[str, Any]],
        rules: Any = (),
        rules_error: Exception | None = None,
        check_runs: list[dict[str, Any]] | None = None,
        check_runs_error: Exception | None = None,
        check_runs_incomplete: bool = False,
        log: str = _FAILING_LOG,
    ) -> None:
        super().__init__(token="test-token")
        self.runs = list(runs)
        self.rules = list(rules) if not isinstance(rules, Exception) else rules
        self.rules_error = rules_error
        self.check_runs = list(check_runs or [])
        self.check_runs_error = check_runs_error
        self.check_runs_incomplete = check_runs_incomplete
        self.log = log
        self.log_downloads: list[int] = []
        self.check_run_refs: list[str] = []

    async def list_workflow_runs_for_check_suite(
        self, owner: str, repo: str, check_suite_id: int
    ) -> ListedItems:
        _ = (owner, repo, check_suite_id)
        return ListedItems(items=list(self.runs), incomplete=False)

    async def list_workflow_runs_for_branch(
        self, owner: str, repo: str, branch: str, **kwargs: Any
    ) -> ListedItems:
        _ = (owner, repo, branch, kwargs)
        return ListedItems(items=[], incomplete=False)

    async def list_check_runs_for_ref(
        self, owner: str, repo: str, ref: str, **kwargs: Any
    ) -> ListedItems:
        _ = (owner, repo, kwargs)
        self.check_run_refs.append(ref)
        if self.check_runs_error is not None:
            raise self.check_runs_error
        return ListedItems(
            items=list(self.check_runs),
            incomplete=self.check_runs_incomplete,
            total_count=len(self.check_runs),
        )

    async def get(self, path: str, **kwargs: Any) -> Any:
        _ = kwargs
        if "/rules/branches/" in path:
            if self.rules_error is not None:
                raise self.rules_error
            return self.rules
        return {}

    async def download_workflow_run_logs(self, owner: str, repo: str, run_id: int) -> bytes:
        _ = (owner, repo)
        self.log_downloads.append(run_id)
        return _zip(self.log)


def _ctx(tmp_path: Path, github: GitHubClient) -> ToolContext:
    state = init_tool_state(owner="acme", name="demo", dir=str(tmp_path))
    primary_repo_state(state).checkout_sha = HEAD_SHA
    return ToolContext(
        agent_id="claude",
        repo=RepoIdentity(owner="acme", name="demo"),
        payload=ResolvedPayload(
            event=PayloadEvent(trigger="pull_request", issue_number=7, is_pr=True),
            shell="restricted",
        ),
        github=github,
        github_installation_token="",
        git_token="",
        api_token="",
        modes=compute_modes("claude"),
        tool_state=state,
        mcp_server_url="",
        tmpdir=str(tmp_path),
        trust_tier="trusted",
        gh_event={
            "pull_request": {
                "number": 7,
                "base": {"ref": "main", "sha": BASE_SHA},
                "head": {"sha": HEAD_SHA},
            }
        },
    )


def _dynamic_run(name: str = "Dependabot (/meat_python_plus)") -> dict[str, Any]:
    return {
        "id": 70,
        "name": name,
        "conclusion": "failure",
        "status": "completed",
        "path": "dynamic/dependabot/update-graph",
        "event": "dynamic",
        "head_sha": HEAD_SHA,
        "check_suite_id": 77,
        "html_url": "https://example.test/run/70",
    }


def _own_run() -> dict[str, Any]:
    return {
        "id": 71,
        "name": "CI",
        "conclusion": "failure",
        "status": "completed",
        "path": ".github/workflows/ci.yml",
        "event": "pull_request",
        "head_sha": HEAD_SHA,
        "check_suite_id": 88,
        "html_url": "https://example.test/run/71",
    }


def _rules_with_context(context: str) -> list[dict[str, Any]]:
    return [
        {
            "type": "required_status_checks",
            "parameters": {
                "strict_required_status_checks_policy": True,
                "required_status_checks": [{"context": context}],
            },
        }
    ]


@pytest.mark.parametrize(
    "path",
    ["dynamic/dependabot/update-graph", ".github/workflows/dependabot.yml"],
    ids=["dynamic-path", "workflow-path"],
)
@pytest.mark.asyncio
async def test_a_foreign_dynamic_failure_is_a_minor_foreign_finding_and_never_blocks(
    path: str, tmp_path: Path
) -> None:
    run = _dynamic_run()
    run["path"] = path
    github = _OriginGitHub(runs=[run], rules=[])
    ctx = _ctx(tmp_path, github)

    await run_ci_intelligence(ctx, check_suite_id=9, pr_diff_paths=[])

    recorded = ci_evidence_findings(ctx.tool_state)
    assert len(recorded) == 1, recorded
    finding = recorded[0]
    assert finding.rule_id == "check-run/foreign"
    assert finding.severity == "Minor"
    assert finding.introduced_by_pr == "false"
    assert "dynamic" in finding.message
    assert path in finding.message
    assert blocking_findings(recorded) == []
    assert github.log_downloads == []


@pytest.mark.asyncio
async def test_an_own_failed_workflow_still_blocks_as_today(tmp_path: Path) -> None:
    github = _OriginGitHub(
        runs=[_own_run()],
        rules=[],
        check_runs=[
            {
                "id": 91,
                "name": "unit-314",
                "status": "completed",
                "conclusion": "failure",
                "app": {"slug": "github-actions"},
                "check_suite": {"id": 88},
                "html_url": "https://example.test/check/91",
            }
        ],
    )
    ctx = _ctx(tmp_path, github)

    await run_ci_intelligence(ctx, check_suite_id=9, pr_diff_paths=["README.md"])

    recorded = ci_evidence_findings(ctx.tool_state)
    assert recorded, "an own workflow failure must still produce a finding"
    assert all(item.rule_id != "check-run/foreign" for item in recorded)
    assert blocking_findings(recorded), "an own unattributed failure still blocks"
    assert github.log_downloads == [71]


@pytest.mark.asyncio
async def test_a_foreign_check_that_is_a_required_context_still_blocks(tmp_path: Path) -> None:
    github = _OriginGitHub(
        runs=[_dynamic_run("Dependabot")],
        rules=_rules_with_context("Required Dependabot gate"),
        check_runs=[
            {
                "id": 93,
                "name": "Required Dependabot gate",
                "status": "completed",
                "conclusion": "failure",
                "app": {"slug": "github-actions"},
                "check_suite": {"id": 77},
                "html_url": "https://example.test/check/93",
            }
        ],
    )
    ctx = _ctx(tmp_path, github)

    await run_ci_intelligence(ctx, check_suite_id=9, pr_diff_paths=["README.md"])

    recorded = ci_evidence_findings(ctx.tool_state)
    assert all(item.rule_id != "check-run/foreign" for item in recorded)
    assert blocking_findings(recorded), "a required context keeps today's classification"
    assert github.log_downloads == [70]


@pytest.mark.parametrize("mode", ["error", "incomplete"])
@pytest.mark.asyncio
async def test_a_check_run_listing_failure_keeps_a_foreign_run_blocking(
    mode: str, tmp_path: Path
) -> None:
    github = _OriginGitHub(
        runs=[_dynamic_run("Dependabot")],
        rules=_rules_with_context("Required Dependabot gate"),
        check_runs=[],
        check_runs_error=RuntimeError("check-run listing failed") if mode == "error" else None,
        check_runs_incomplete=mode == "incomplete",
    )
    ctx = _ctx(tmp_path, github)

    await run_ci_intelligence(ctx, check_suite_id=9, pr_diff_paths=["README.md"])

    recorded = ci_evidence_findings(ctx.tool_state)
    assert all(item.rule_id != "check-run/foreign" for item in recorded)
    assert blocking_findings(recorded), "an unreadable check-run listing must fail closed"
    assert github.log_downloads == [70]


@pytest.mark.asyncio
async def test_a_rules_api_failure_keeps_todays_classification(tmp_path: Path) -> None:
    github = _OriginGitHub(
        runs=[_dynamic_run()],
        rules_error=RuntimeError("rules API unavailable"),
    )
    ctx = _ctx(tmp_path, github)

    await run_ci_intelligence(ctx, check_suite_id=9, pr_diff_paths=["README.md"])

    recorded = ci_evidence_findings(ctx.tool_state)
    assert all(item.rule_id != "check-run/foreign" for item in recorded)
    assert blocking_findings(recorded), "a rules listing failure fails closed"
    assert github.log_downloads == [70]


@pytest.mark.asyncio
async def test_a_check_run_without_app_metadata_is_not_downgraded(tmp_path: Path) -> None:
    successful_own_run = {
        "id": 73,
        "name": "CI",
        "conclusion": "success",
        "status": "completed",
        "path": ".github/workflows/ci.yml",
        "event": "pull_request",
        "head_sha": HEAD_SHA,
        "check_suite_id": 88,
        "html_url": "https://example.test/run/73",
    }
    github = _OriginGitHub(
        runs=[successful_own_run],
        rules=[],
        check_runs=[
            {
                "id": 94,
                "name": "mystery check",
                "status": "completed",
                "conclusion": "failure",
                "check_suite": {"id": 88},
                "html_url": "https://example.test/check/94",
            }
        ],
    )
    ctx = _ctx(tmp_path, github)

    await run_ci_intelligence(ctx, check_suite_id=9, pr_diff_paths=[])

    recorded = ci_evidence_findings(ctx.tool_state)
    assert all(item.rule_id != "check-run/foreign" for item in recorded)


def test_a_successful_foreign_run_is_kept_for_later_ingest() -> None:
    from mergecraft.ci.origin import classify_origins, index_run_origins

    run = _dynamic_run()
    run["conclusion"] = "success"
    runs = [run]
    report = classify_origins(runs, [], index_run_origins(runs), set())

    assert report.runs == runs
    assert report.findings == []


@pytest.mark.parametrize(
    ("app_slug", "check_suite_id"),
    [("dependabot", 77), ("github-actions", 77)],
    ids=["foreign-app", "actions-belongs-to-foreign-run"],
)
@pytest.mark.asyncio
async def test_a_foreign_failed_check_run_is_minor_and_never_blocks(
    app_slug: str, check_suite_id: int, tmp_path: Path
) -> None:
    successful_foreign_run = {
        "id": 72,
        "name": "Dependabot",
        "conclusion": "success",
        "status": "completed",
        "path": "dynamic/dependabot/update-graph",
        "event": "dynamic",
        "head_sha": HEAD_SHA,
        "check_suite_id": 77,
        "html_url": "https://example.test/run/72",
    }
    github = _OriginGitHub(
        runs=[successful_foreign_run],
        rules=[],
        check_runs=[
            {
                "id": 92,
                "name": "Dependabot update",
                "status": "completed",
                "conclusion": "failure",
                "app": {"slug": app_slug},
                "check_suite": {"id": check_suite_id},
                "html_url": "https://example.test/check/92",
            }
        ],
    )
    ctx = _ctx(tmp_path, github)

    await run_ci_intelligence(ctx, check_suite_id=9, pr_diff_paths=[])

    recorded = ci_evidence_findings(ctx.tool_state)
    assert len(recorded) == 1, recorded
    finding = recorded[0]
    assert finding.rule_id == "check-run/foreign"
    assert finding.severity == "Minor"
    assert finding.introduced_by_pr == "false"
    assert "Dependabot update" in finding.message
    assert blocking_findings(recorded) == []
