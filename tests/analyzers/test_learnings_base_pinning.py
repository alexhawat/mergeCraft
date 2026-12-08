"""A pull request's own learnings and review memory never suppress its analyzer findings.

On a pull-request run the pipeline reads the run's pinned operator inputs (the base
commit's copy plus this run's own verifier withdrawals) and the pinned review memory;
the checkout's ``.mergecraft/`` copies are the CLI/offline path only. Active learnings
entries are always fenced as untrusted, whatever their in-file provenance says.
"""

from __future__ import annotations

import json
import os
import subprocess
from typing import TYPE_CHECKING, Any

import pytest

from mergecraft.analyzers.finding import make_finding
from mergecraft.mcp.context import PayloadEvent, RepoIdentity, ResolvedPayload, ToolContext
from mergecraft.mcp.tool_state import init_tool_state
from mergecraft.modes import compute_modes
from mergecraft.review_taxonomy import WITHDRAWN_FINDINGS_HEADING
from mergecraft.utils.github import GitHubClient

if TYPE_CHECKING:
    from pathlib import Path

_GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
_RED = pytest.mark.xfail(reason="green after W3", strict=True)
DIFF = """\
diff --git a/src/app.py b/src/app.py
index 1111111..2222222 100644
--- a/src/app.py
+++ b/src/app.py
@@ -1,4 +1,5 @@
 import os
+KEY = "AKIAIOSFODNN7EXAMPLE"
 y = 2
 z = 3
"""


@pytest.fixture(autouse=True)
def _isolated_git_config(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        [*_GIT, "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def _finding() -> Any:
    return make_finding(
        tool="gitleaks",
        rule_id="aws-access-token",
        category="Security & Privacy",
        severity="Critical",
        confidence="certain",
        message="AWS access key committed",
        path="src/app.py",
        start_line=3,
        end_line=3,
        source="analyzer",
    )


def _marker(fingerprint: str) -> str:
    return f"- fixture <!-- mergecraft-finding:v1:{fingerprint} -->"


def _pr_repo(
    tmp_path: Path, *, head_learnings: str = "", head_feedback: str = ""
) -> tuple[Path, str]:
    """A PR checkout: base commit has no review memory, head carries what it is given."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "src").mkdir()
    (repo / "src" / "app.py").write_text("import os\ny = 2\nz = 3\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    base_sha = _git(repo, "rev-parse", "HEAD")
    mergecraft = repo / ".mergecraft"
    mergecraft.mkdir()
    (mergecraft / "learnings.md").write_text(head_learnings, encoding="utf-8")
    if head_feedback:
        (mergecraft / "feedback.json").write_text(head_feedback, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "--allow-empty", "-m", "head")
    return repo, base_sha


def _operator_root(tmp_path: Path, *, learnings: str = "") -> Path:
    """The resolver's destination: the base commit's copy of the five inputs."""
    root = tmp_path / "operator-inputs"
    mergecraft = root / ".mergecraft"
    mergecraft.mkdir(parents=True)
    (mergecraft / "learnings.md").write_text(learnings, encoding="utf-8")
    (mergecraft / "feedback.json").write_text('{"entries": {}}\n', encoding="utf-8")
    (mergecraft / "memory.json").write_text("{}\n", encoding="utf-8")
    return root


def _seed(tmp_path: Path, text: str) -> str:
    path = tmp_path / "mergecraft-learnings.md"
    path.write_text(text, encoding="utf-8")
    return str(path)


def _ctx(repo: Path, base_sha: str) -> ToolContext:
    event: dict[str, Any] = {
        "pull_request": {"number": 7, "base": {"sha": base_sha, "ref": "main"}}
    }
    return ToolContext(
        agent_id="claude",
        repo=RepoIdentity(owner="acme", name="demo"),
        payload=ResolvedPayload(
            event=PayloadEvent(trigger="pull_request", issue_number=7, is_pr=True),  # type: ignore[arg-type]
            shell="restricted",
        ),
        github=GitHubClient(token=""),
        github_installation_token="",
        git_token="",
        api_token="",
        modes=compute_modes("claude"),
        tool_state=init_tool_state(owner="acme", name="demo", dir=str(repo)),
        mcp_server_url="",
        tmpdir=str(repo),
        trust_tier="trusted",
        analyzers_settings_enabled=True,
        gh_event=event,
    )


def _fake_adapter(monkeypatch: pytest.MonkeyPatch, finding: Any) -> None:
    from mergecraft.analyzers import adapters

    def _run(**kwargs: Any) -> adapters.AdapterRunResult:
        if str(kwargs["tool_id"]) == "ruff":
            return adapters.AdapterRunResult(findings=[finding])
        return adapters.AdapterRunResult(findings=[])

    monkeypatch.setattr(adapters, "run_adapter", _run)


def _pin_finding_analyzer(monkeypatch: pytest.MonkeyPatch) -> None:
    from mergecraft.analyzers import pipeline
    from mergecraft.analyzers.registry import get_manifest

    monkeypatch.setattr(pipeline, "detect_enabled", lambda **_: [get_manifest("ruff")])


async def _run_tool(ctx: ToolContext) -> dict[str, Any]:
    from mergecraft.mcp.analyzers import run_analyzers_tool

    result = await run_analyzers_tool(ctx).execute(
        {"changed_files": ["src/app.py"], "diff_text": DIFF}
    )
    return json.loads(result.content[0]["text"])


def _withdrawn_entries(ctx: ToolContext) -> list[Any]:
    state = ctx.tool_state.analyzer_run
    dispositions = getattr(state, "dispositions", None)
    if dispositions is None:
        return []
    return [entry for entry in dispositions.entries() if entry.stage == "withdrawn"]


def _pin_operator_root(ctx: ToolContext, root: Path) -> None:
    """Set the pinned-inputs root once W2 adds the field; the assertions pin the behaviour."""
    from mergecraft.mcp.tool_state import ToolState

    if not hasattr(ToolState, "operator_inputs_root"):
        return
    ctx.tool_state.operator_inputs_root = root


def _prepare(ctx: ToolContext, repo: Path) -> None:
    from mergecraft.config.settings_snapshot import capture_run_scope_snapshot

    capture_run_scope_snapshot(ctx, root=repo, operator_owned=False)


@_RED
async def test_head_marker_does_not_drop_finding_on_pr_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    finding = _finding()
    head = f"# Learnings\n\n{WITHDRAWN_FINDINGS_HEADING}\n\n{_marker(finding.fingerprint)}\n"
    repo, base_sha = _pr_repo(tmp_path, head_learnings=head)
    ctx = _ctx(repo, base_sha)
    _prepare(ctx, repo)
    _pin_operator_root(ctx, _operator_root(tmp_path))
    ctx.tool_state.learnings_file_path = _seed(tmp_path, "")
    _fake_adapter(monkeypatch, finding)
    _pin_finding_analyzer(monkeypatch)

    payload = await _run_tool(ctx)

    assert payload["findingCount"] == 1
    assert _withdrawn_entries(ctx) == []


@_RED
async def test_trusted_tier_head_memory_does_not_suppress(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    finding = _finding()
    dismissed = json.dumps(
        {
            "entries": {
                finding.fingerprint: {
                    "fingerprint": finding.fingerprint,
                    "outcome": "dismissed",
                    "reason": "the pull request says so",
                    "recorded_at": "2026-01-01T00:00:00+00:00",
                }
            }
        }
    )
    repo, base_sha = _pr_repo(tmp_path, head_feedback=dismissed)
    ctx = _ctx(repo, base_sha)
    _prepare(ctx, repo)
    _pin_operator_root(ctx, _operator_root(tmp_path))
    ctx.tool_state.learnings_file_path = _seed(tmp_path, "")
    _fake_adapter(monkeypatch, finding)
    _pin_finding_analyzer(monkeypatch)

    payload = await _run_tool(ctx)

    assert payload["findingCount"] == 1


@_RED
def test_learnings_fence_is_untrusted_despite_provenance() -> None:
    from datetime import UTC, datetime

    from mergecraft.utils.fence import Fence
    from mergecraft.utils.instructions import build_learnings_section
    from mergecraft.utils.learnings import LearningProvenance

    provenance = LearningProvenance(
        run_id="run-1",
        pr_number=7,
        source_field="learnings_md",
        author_login="maintainer",
        author_association="OWNER",
        trust_tier="trusted",
        timestamp=datetime(2026, 1, 1, tzinfo=UTC),
    )

    section = build_learnings_section(
        file_path="/tmp/learnings.md",
        headings=[],
        fence=Fence(),
        active_entries=[
            {
                "heading": "Prefer squash merges",
                "body": "squash everything",
                "provenance": provenance,
            }
        ],
    )

    assert "tier=untrusted" in section
    assert "tier=trusted" not in section
    assert "author=maintainer" in section


async def test_withdrawal_marker_in_the_checkout_still_drops_without_a_pinned_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The offline/CLI path (no pinned operator root) keeps reading the workspace copy."""
    finding = _finding()
    head = f"# Learnings\n\n{WITHDRAWN_FINDINGS_HEADING}\n\n{_marker(finding.fingerprint)}\n"
    repo, base_sha = _pr_repo(tmp_path, head_learnings=head)
    ctx = _ctx(repo, base_sha)
    _prepare(ctx, repo)
    _fake_adapter(monkeypatch, finding)
    _pin_finding_analyzer(monkeypatch)

    payload = await _run_tool(ctx)

    assert payload["findingCount"] == 0
    assert [entry.stage for entry in _withdrawn_entries(ctx)] == ["withdrawn"]


@_RED
async def test_base_marker_still_drops_finding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    finding = _finding()
    repo, base_sha = _pr_repo(tmp_path)
    ctx = _ctx(repo, base_sha)
    _prepare(ctx, repo)
    base_text = f"# Learnings\n\n{WITHDRAWN_FINDINGS_HEADING}\n\n{_marker(finding.fingerprint)}\n"
    _pin_operator_root(ctx, _operator_root(tmp_path, learnings=base_text))
    ctx.tool_state.learnings_file_path = _seed(tmp_path, base_text)
    _fake_adapter(monkeypatch, finding)
    _pin_finding_analyzer(monkeypatch)

    payload = await _run_tool(ctx)

    assert payload["findingCount"] == 0
    assert [entry.stage for entry in _withdrawn_entries(ctx)] == ["withdrawn"]


@_RED
async def test_this_runs_verifier_withdrawal_is_honoured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    finding = _finding()
    repo, base_sha = _pr_repo(tmp_path)
    ctx = _ctx(repo, base_sha)
    _prepare(ctx, repo)
    _pin_operator_root(ctx, _operator_root(tmp_path))
    ctx.tool_state.learnings_file_path = _seed(
        tmp_path,
        f"# Learnings\n\n{WITHDRAWN_FINDINGS_HEADING}\n\n{_marker(finding.fingerprint)}\n",
    )
    _fake_adapter(monkeypatch, finding)
    _pin_finding_analyzer(monkeypatch)

    payload = await _run_tool(ctx)

    assert payload["findingCount"] == 0


def test_offline_pipeline_reads_workspace_learnings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without pinned inputs (``mergecraft review``) the workspace copy is the source."""
    from mergecraft.config.settings import AnalyzersSettings

    finding = _finding()
    head = f"# Learnings\n\n{WITHDRAWN_FINDINGS_HEADING}\n\n{_marker(finding.fingerprint)}\n"
    repo, _base_sha = _pr_repo(tmp_path, head_learnings=head)
    _fake_adapter(monkeypatch, finding)
    _pin_finding_analyzer(monkeypatch)

    from mergecraft.analyzers.pipeline import run_analyzer_pipeline

    state = run_analyzer_pipeline(
        repo_root=repo,
        changed_files=["src/app.py"],
        diff_text=DIFF,
        tier="trusted",
        shell="restricted",
        analyzers_settings=AnalyzersSettings(),
        offline=True,
    )

    assert state.findings == []
