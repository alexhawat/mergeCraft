"""Revert-proof artifact ingest, attribution, and C-D2 behaviour."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from mergecraft.ci.revert_proof import build_revert_proof_receipt_json
from mergecraft.config.settings import GateMode, default_settings
from mergecraft.config.settings_snapshot import RepoSettingsSnapshot
from mergecraft.mcp.context import PayloadEvent, RepoIdentity, ResolvedPayload, ToolContext
from mergecraft.mcp.tool_state import init_tool_state
from mergecraft.modes import compute_modes
from mergecraft.scm.types import ListedItems
from mergecraft.utils.github import GitHubClient
from tests.ci.support_crap import CRAP_FIXTURES, REPO_ROOT, import_ci, zip_artifact

_FIXTURES = REPO_ROOT / "tests" / "analyzers" / "fixtures" / "revert-proof"
BASE = "a" * 40
HEAD = "b" * 40

_DIFF = """\
diff --git a/tests/test_mod.py b/tests/test_mod.py
--- a/tests/test_mod.py
+++ b/tests/test_mod.py
@@ -1,3 +1,4 @@
 def test_watch():
+    assert True
     pass
"""


class _ArtifactGitHub(GitHubClient):
    def __init__(self, *, artifacts: list[dict[str, Any]], archives: dict[int, bytes]) -> None:
        super().__init__(token="test-token")
        self.artifacts = artifacts
        self.archives = archives
        self.list_calls = 0
        self.download_calls = 0

    async def list_workflow_run_artifacts(self, owner: str, repo: str, run_id: int) -> ListedItems:
        _ = (owner, repo, run_id)
        self.list_calls += 1
        return ListedItems(items=list(self.artifacts), incomplete=False)

    async def download_artifact_zip(self, owner: str, repo: str, artifact_id: int) -> bytes:
        _ = (owner, repo)
        self.download_calls += 1
        return self.archives[artifact_id]


def _ctx(
    tmp_path: Path,
    *,
    github: GitHubClient,
    snapshot: RepoSettingsSnapshot | None = None,
) -> ToolContext:
    return ToolContext(
        agent_id="claude",
        repo=RepoIdentity(owner="acme", name="demo"),
        payload=ResolvedPayload(
            event=PayloadEvent(trigger="pull_request", issue_number=42, is_pr=True),
            status_checks=True,
            shell="restricted",
        ),
        github=github,
        github_installation_token="",
        git_token="",
        api_token="",
        modes=compute_modes("claude"),
        tool_state=init_tool_state(owner="acme", name="demo", dir=str(tmp_path)),
        mcp_server_url="",
        tmpdir=str(tmp_path),
        trust_tier="trusted",
        resolved_model="claude-sonnet-4-5",
        repo_settings_snapshot=snapshot,
        gh_event={
            "pull_request": {
                "base": {"sha": BASE},
                "head": {"sha": HEAD},
            }
        },
    )


def _revert_proof() -> Any:
    return import_ci("revert_proof")


def _mode_snapshot(tmp_path: Path, mode: GateMode) -> RepoSettingsSnapshot:
    settings = default_settings()
    settings.revert_proof.mode = mode
    return RepoSettingsSnapshot(settings=settings, config_hash="", repo_root=tmp_path)


def test_junit_built_receipt_end_to_end_finds_weak_test() -> None:
    module = _revert_proof()
    junit = (_FIXTURES / "pytest-junit.xml").read_text(encoding="utf-8")
    document = build_revert_proof_receipt_json(merge_base_sha=BASE, head_sha=HEAD, junit_xml=junit)
    parsed = module.parse_revert_proof_artifact(document, filename="revert-proof.json")
    result = module.revert_proof_findings(
        parsed, diff=_DIFF, mode="shadow", merge_base_sha=BASE, head_sha=HEAD
    )
    assert len(result.findings) == 1
    assert result.findings[0].rule_id == "revert-proof-weak"


def test_sha_mismatch_suppresses_findings() -> None:
    module = _revert_proof()
    document = (_FIXTURES / "weak-pass.json").read_text(encoding="utf-8")
    parsed = module.parse_revert_proof_artifact(document)
    result = module.revert_proof_findings(
        parsed,
        diff=_DIFF,
        merge_base_sha="c" * 40,
        head_sha="d" * 40,
    )
    assert result.findings == []


def test_unsupported_artifact_format_records_skip() -> None:
    module = _revert_proof()
    parsed = module.parse_revert_proof_artifact("not json at all", filename="report.txt")
    assert parsed.skip_reason is not None


def test_weak_test_on_changed_path_is_evidence() -> None:
    module = _revert_proof()
    document = (_FIXTURES / "weak-pass.json").read_text(encoding="utf-8")
    parsed = module.parse_revert_proof_artifact(document, filename="revert-proof.json")
    result = module.revert_proof_findings(
        parsed,
        diff=_DIFF,
        mode="shadow",
        merge_base_sha=BASE,
        head_sha=HEAD,
    )
    rule_ids = {item.rule_id for item in result.findings}
    assert "revert-proof-weak" in rule_ids
    assert len(result.findings) == 1
    assert result.findings[0].path == "tests/test_mod.py"


def test_pass_on_unchanged_test_path_is_not_emitted() -> None:
    module = _revert_proof()
    document = json.dumps(
        {
            "schema": "mergecraft.revert-proof/1",
            "merge_base_sha": BASE,
            "head_sha": HEAD,
            "tests": [
                {
                    "id": "tests/test_other.py::test_unchanged",
                    "status": "passed",
                    "file": "tests/test_other.py",
                }
            ],
        }
    )
    parsed = module.parse_revert_proof_artifact(document)
    result = module.revert_proof_findings(parsed, diff=_DIFF, merge_base_sha=BASE, head_sha=HEAD)
    assert result.findings == []


@pytest.mark.asyncio
async def test_undeclared_revert_proof_makes_no_api_call(tmp_path: Path) -> None:
    github = _ArtifactGitHub(artifacts=[], archives={})
    ctx = _ctx(tmp_path, github=github)
    result = await _revert_proof().collect_ci_revert_proof_findings(
        ctx,
        client=github,
        runs=[{"id": 88}],
        artifacts=[],
        diff=_DIFF,
    )
    assert result.findings == []
    assert github.list_calls == 0
    assert github.download_calls == 0


@pytest.mark.asyncio
async def test_declared_failed_check_emits_finding_never_substitution(tmp_path: Path) -> None:
    check_run = json.loads(
        (CRAP_FIXTURES / "ingest" / "declared-failed" / "check-run.json").read_text(
            encoding="utf-8"
        )
    )
    check_run["name"] = "revert-proof-json"
    github = _ArtifactGitHub(artifacts=[], archives={})
    ctx = _ctx(tmp_path, github=github)
    result = await _revert_proof().collect_ci_revert_proof_findings(
        ctx,
        client=github,
        runs=[{"id": 88}],
        artifacts=["revert-proof-json"],
        diff=_DIFF,
        check_runs=[check_run],
    )
    assert result.findings
    checked_items = list(result.findings)
    assert checked_items
    assert all(item.source == "ci" for item in checked_items)
    assert result.substitutions == []
    assert github.download_calls == 0


@pytest.mark.asyncio
async def test_declared_missing_artifact_emits_finding(tmp_path: Path) -> None:
    github = _ArtifactGitHub(artifacts=[], archives={})
    ctx = _ctx(tmp_path, github=github)
    result = await _revert_proof().collect_ci_revert_proof_findings(
        ctx,
        client=github,
        runs=[{"id": 88}],
        artifacts=["revert-proof-json"],
        diff=_DIFF,
        check_runs=[{"name": "revert-proof-json", "conclusion": "success", "status": "completed"}],
    )
    assert any(item.rule_id == "revert-proof/missing-artifact" for item in result.findings)
    assert github.download_calls == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mode", "expected_scope", "reaches"),
    [
        pytest.param("shadow", "run", False, id="shadow"),
        pytest.param("enforce", "change", True, id="enforce"),
    ],
)
async def test_successful_artifact_emits_finding_by_mode(
    tmp_path: Path, mode: GateMode, expected_scope: str, reaches: bool
) -> None:
    document = (_FIXTURES / "weak-pass.json").read_text(encoding="utf-8")
    github = _ArtifactGitHub(
        artifacts=[{"id": 11, "name": "revert-proof-json"}],
        archives={11: zip_artifact("weak-pass.json", document)},
    )
    ctx = _ctx(tmp_path, github=github, snapshot=_mode_snapshot(tmp_path, mode))
    result = await _revert_proof().collect_ci_revert_proof_findings(
        ctx,
        client=github,
        runs=[{"id": 88}],
        artifacts=["revert-proof-json"],
        diff=_DIFF,
        check_runs=[{"name": "revert-proof-json", "conclusion": "success", "status": "completed"}],
    )
    weak = [item for item in result.findings if item.rule_id == "revert-proof-weak"]
    assert weak
    assert all(item.scope == expected_scope for item in weak)
    assert result.reaches_has_blockers is reaches
