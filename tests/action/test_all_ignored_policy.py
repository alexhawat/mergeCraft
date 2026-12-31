"""A pull request whose every path is ignored still meets the repository's policy.

The ``ignore_paths`` gate skips the agent when every changed file is ignored. That
must not skip policy: the default ignore list covers lock files and generated
directories, which policy rules commonly target. The gate keeps the agent skip,
evaluates policy on the complete changed-path list, and a blocking rule reaches the
evidence packet and the ``mergecraft-approval`` check. The listing the gate trusts is
read for the run's own head and base commits; a listing that cannot be pinned, or
that is truncated, is not proof that every path is ignored, so the review runs.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from tests.support.policy_fixtures import commit_all, init_git_repo, rule, write_policy
from tests.support.publication import RecordingReviewGitHub
from tests.support.tool_context import make_tool_context

from mergecraft.action.review_policy import _ignore_paths_gate, _skip_without_review_diff
from mergecraft.action.review_state import RunContext, SkipAgentReview
from mergecraft.config.settings import RepoSettings
from mergecraft.evidence.run_packet import resolve_prepared_run_packet
from mergecraft.utils.status_checks import report_status_checks

HEAD_SHA = "a" * 40
MOVED_HEAD_SHA = "c" * 40
LOCK_RULE = "deps.lockfile-owner"
ALL_IGNORED = ["poetry.lock", "web/package-lock.json"]


class _PullGitHub(RecordingReviewGitHub):
    """Serves one pull request's identity and its files listing; records checks."""

    def __init__(
        self,
        files: list[str],
        *,
        head_sha: str,
        base_sha: str,
        live_head_sha: str | None = None,
        full_pages: bool = False,
    ) -> None:
        super().__init__()
        self.files = files
        self.head_sha = head_sha
        self.base_sha = base_sha
        self.live_head_sha = live_head_sha or head_sha
        self.full_pages = full_pages
        self.posts: list[tuple[str, Any]] = []

    async def get_pull(self, owner: str, repo: str, pull_number: int) -> dict[str, Any]:
        del owner, repo, pull_number
        return {
            "number": 7,
            "head": {"sha": self.live_head_sha},
            "base": {"sha": self.base_sha},
        }

    async def get(self, path: str, **kwargs: Any) -> Any:
        if path.endswith("/pulls/7/files"):
            params = kwargs.get("params") or {}
            page_size = int(params.get("per_page") or 100)
            if self.full_pages:
                # Every page is full: the bounded walk never reaches the end.
                return [{"filename": f"vendor/{index}.lock"} for index in range(page_size)]
            if int(params.get("page") or 1) > 1:
                return []
            return [{"filename": name} for name in self.files]
        msg = f"unexpected GitHub read: {path}"
        raise AssertionError(msg)

    async def post(self, path: str, **kwargs: Any) -> Any:
        self.posts.append((path, kwargs.get("json")))
        return {}

    def approval_checks(self) -> list[dict[str, Any]]:
        return [
            body
            for path, body in self.posts
            if path.endswith("/check-runs") and body.get("name") == "mergecraft-approval"
        ]


def _base_repo(tmp_path: Path, *, rules: list[dict[str, Any]]) -> tuple[Path, str]:
    """A real repository whose base commit carries the policy that judges the PR."""
    repo = init_git_repo(tmp_path / "repo")
    (repo / "poetry.lock").write_text("# base lock\n", encoding="utf-8")
    write_policy(repo, rules=rules)
    return repo, commit_all(repo, "base with policy")


def _run(
    tmp_path: Path,
    *,
    rules: list[dict[str, Any]],
    files: list[str] | None = None,
    event_head: str | None = HEAD_SHA,
    live_head_sha: str | None = None,
    full_pages: bool = False,
    event_base: str | None = None,
) -> tuple[RunContext, _PullGitHub]:
    repo, base_sha = _base_repo(tmp_path, rules=rules)
    base_sha = event_base or base_sha
    github = _PullGitHub(
        files if files is not None else ALL_IGNORED,
        head_sha=HEAD_SHA,
        base_sha=base_sha,
        live_head_sha=live_head_sha,
        full_pages=full_pages,
    )
    tmpdir = tmp_path / "run"
    tmpdir.mkdir()
    ctx = make_tool_context(tmpdir, trust_tier="trusted", github=github)
    from mergecraft.mcp.tool_state import primary_repo_state

    primary_repo_state(ctx.tool_state).dir = str(repo)
    ctx.tool_state.pr_number = 7
    ctx.authority_trust = "trusted"
    ctx.payload.status_checks = True
    pull: dict[str, Any] = {"number": 7, "base": {"sha": base_sha}}
    if event_head is not None:
        pull["head"] = {"sha": event_head}
    run = RunContext(
        settings=RepoSettings(),
        tool_state=ctx.tool_state,
        tool_context=ctx,
        gh_event={"pull_request": pull},
        settings_snapshot_operator_owned=True,
    )
    return run, github


@pytest.fixture(autouse=True)
def _pull_request_event(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request_target")
    monkeypatch.delenv("INPUT_IGNORE_PATHS", raising=False)
    monkeypatch.delenv("GITHUB_BASE_REF", raising=False)


def _rule_ids(packet: Any) -> set[str]:
    return {str(getattr(row, "rule_id", "")) for row in packet.findings}


@pytest.mark.asyncio
async def test_blocking_policy_on_an_all_ignored_pull_request_fails_approval(
    tmp_path: Path,
) -> None:
    """The agent is skipped, the lockfile rule still fires and closes the approval gate."""
    run, github = _run(tmp_path, rules=[rule(LOCK_RULE, scope={"path": "**/*.lock"})])

    out = await _ignore_paths_gate(run)

    assert isinstance(out, SkipAgentReview), "the agent is still skipped"
    _skip_without_review_diff(run, out)
    assert run.tool_context is not None
    packet = resolve_prepared_run_packet(run.tool_context, run_succeeded=True)
    assert packet is not None
    assert LOCK_RULE in _rule_ids(packet), packet.findings
    assert packet.decision is not None
    assert packet.decision.verdict == "failure", packet.decision
    await report_status_checks(run.tool_context, run_succeeded=True, packet=packet)
    conclusions = [body.get("conclusion") for body in github.approval_checks()]
    assert conclusions == ["failure"], github.approval_checks()


@pytest.mark.asyncio
async def test_a_listing_without_the_event_head_reviews(tmp_path: Path) -> None:
    """With no head to pin the listing to, the run cannot prove every path is ignored."""
    run, _github = _run(tmp_path, rules=[], event_head=None)

    assert await _ignore_paths_gate(run) is None
    assert run.tool_state is not None
    assert run.tool_state.triage is None


@pytest.mark.asyncio
async def test_a_listing_for_a_moved_head_reviews(tmp_path: Path) -> None:
    """The live pull request moved past the run's head: its listing is not this run's."""
    run, _github = _run(tmp_path, rules=[], live_head_sha=MOVED_HEAD_SHA)

    assert await _ignore_paths_gate(run) is None
    assert run.tool_state is not None
    assert run.tool_state.triage is None


@pytest.mark.asyncio
async def test_a_truncated_listing_reviews(tmp_path: Path) -> None:
    """A listing that hit its page cap is not proof that every path is ignored."""
    run, _github = _run(tmp_path, rules=[], full_pages=True)

    assert await _ignore_paths_gate(run) is None
    assert run.tool_state is not None
    assert run.tool_state.triage is None


@pytest.mark.asyncio
async def test_no_matching_rule_keeps_nothing_to_review(tmp_path: Path) -> None:
    """A rule that names no changed path leaves today's neutral "nothing to review"."""
    run, github = _run(
        tmp_path, rules=[rule("src.owner", scope={"path": "src/**"})], files=["CHANGELOG.md"]
    )

    out = await _ignore_paths_gate(run)

    assert isinstance(out, SkipAgentReview)
    assert out.reason.startswith("nothing to review")
    _skip_without_review_diff(run, out)
    assert run.tool_context is not None
    packet = resolve_prepared_run_packet(run.tool_context, run_succeeded=True)
    assert packet is not None
    assert packet.decision is not None
    assert packet.decision.verdict == "neutral", packet.decision
    assert "src.owner" not in _rule_ids(packet)
    await report_status_checks(run.tool_context, run_succeeded=True, packet=packet)
    conclusions = [body.get("conclusion") for body in github.approval_checks()]
    assert conclusions == ["neutral"], github.approval_checks()


@pytest.mark.asyncio
async def test_a_pull_request_with_one_reviewed_path_still_reviews(tmp_path: Path) -> None:
    """The gate's policy step never turns a mixed pull request into a skip."""
    run, _github = _run(
        tmp_path,
        rules=[rule(LOCK_RULE, scope={"path": "**/*.lock"})],
        files=["poetry.lock", "src/app.py"],
    )

    assert await _ignore_paths_gate(run) is None
    assert run.tool_state is not None
    assert run.tool_state.triage is None


#: A base commit this checkout does not have, as after a shallow checkout of the
#: default branch: nothing on the skip path fetches the pull request's base.
ABSENT_BASE_SHA = "b" * 40


@pytest.mark.asyncio
async def test_an_absent_base_commit_reviews(tmp_path: Path) -> None:
    """Without the base commit, policy would be read from the workspace copy: doubt."""
    run, _github = _run(
        tmp_path,
        rules=[rule(LOCK_RULE, scope={"path": "**/*.lock"})],
        event_base=ABSENT_BASE_SHA,
    )

    assert await _ignore_paths_gate(run) is None
    assert run.tool_state is not None
    assert run.tool_state.triage is None
    assert run.tool_state.ignored_review_paths == []


@pytest.mark.asyncio
async def test_a_present_base_commit_still_skips(tmp_path: Path) -> None:
    """The base commit is in the checkout: its policy judges the skip, as before."""
    run, _github = _run(tmp_path, rules=[rule("src.owner", scope={"path": "src/**"})])

    out = await _ignore_paths_gate(run)

    assert isinstance(out, SkipAgentReview)
    assert run.tool_state is not None
    assert run.tool_state.triage is not None
    assert run.tool_state.triage.recognizer == "ignorePaths"


@pytest.mark.asyncio
async def test_an_operator_owned_policy_skips_without_the_base_commit(tmp_path: Path) -> None:
    """An operator-owned policy snapshot does not read the base, so its absence is no doubt."""
    from mergecraft.config.settings_snapshot import capture_repo_settings_snapshot
    from mergecraft.mcp.tool_state import primary_repo_state
    from mergecraft.policy.review import load_repo_policy

    run, _github = _run(
        tmp_path,
        rules=[rule(LOCK_RULE, scope={"path": "**/*.lock"})],
        event_base=ABSENT_BASE_SHA,
    )
    assert run.tool_context is not None
    repo = Path(str(primary_repo_state(run.tool_context.tool_state).dir))
    run.tool_context.repo_settings_snapshot = capture_repo_settings_snapshot(
        root=repo,
        operator_owned=True,
        policy=load_repo_policy(repo, operator_owned=True),
    )

    out = await _ignore_paths_gate(run)

    assert isinstance(out, SkipAgentReview)
    _skip_without_review_diff(run, out)
    packet = resolve_prepared_run_packet(run.tool_context, run_succeeded=True)
    assert packet is not None
    assert LOCK_RULE in _rule_ids(packet), packet.findings


@pytest.mark.asyncio
@pytest.mark.parametrize("filename", ["poetry.lock", "pkg/Pipfile.lock", "go.sum"])
async def test_lockfile_alone_fails_approval_without_repo_rules(
    tmp_path: Path, filename: str
) -> None:
    run, github = _run(tmp_path, rules=[], files=[filename])
    out = await _ignore_paths_gate(run)
    assert isinstance(out, SkipAgentReview)
    _skip_without_review_diff(run, out)
    assert run.tool_context is not None
    packet = resolve_prepared_run_packet(run.tool_context, run_succeeded=True)
    assert packet is not None
    assert "unreviewed-dependency-lockfile" in _rule_ids(packet)
    await report_status_checks(run.tool_context, run_succeeded=True, packet=packet)
    assert [body.get("conclusion") for body in github.approval_checks()] == ["failure"]
