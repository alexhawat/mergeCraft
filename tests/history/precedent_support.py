"""One synthetic review run with published findings and an index to look them up in.

Everything here is made up. The run's own pull request is number 7 of
``acme/demo``, which the demo index of ``query_support`` also holds, so a lookup
that forgot to leave it out would be seen.
"""

from __future__ import annotations

import base64
import importlib
import json
from importlib.util import find_spec
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from mergecraft.action.review_state import RunContext
from mergecraft.agents.verifier import AgentFinding
from mergecraft.config.settings import RepoSettings
from mergecraft.mcp.tool_state import ReviewRecord, TerminalSubmission
from mergecraft.review_taxonomy import finding_fingerprint
from tests.history.query_support import RETRY_PATH, RETRY_TEXT, build_index, demo_records
from tests.support.tool_context import make_tool_context

if TYPE_CHECKING:
    import pytest

    from mergecraft.mcp.context import ToolContext
    from mergecraft.scm.protocol import ScmProvider

REPOSITORY = "acme/demo"
PULL = 7
HEAD = "d" * 40
OTHER_PATH = "src/none.py"
OTHER_TEXT = "Zebra xylophone."
STATUS_ENV = "MERGECRAFT_HISTORY_STATUS"


def module(name: str) -> Any:
    """Import a module of the feature, failing on an assertion while it is missing."""
    assert find_spec(name) is not None, f"{name} does not exist"
    return importlib.import_module(name)


def agent_finding(path: str, text: str) -> AgentFinding:
    """Return one finding as the reviewer submitted it."""
    return AgentFinding(path=path, body=text, severity="Major", line=12)


def pull_request_event(*, fork: bool = False) -> dict[str, Any]:
    """Return the pull request event of the run."""
    head = "somebody/demo" if fork else REPOSITORY
    return {
        "action": "synchronize",
        "repository": {"id": 1, "full_name": REPOSITORY, "default_branch": "main"},
        "pull_request": {
            "number": PULL,
            "head": {"sha": HEAD, "repo": {"id": 2 if fork else 1, "full_name": head}},
            "base": {"sha": "e" * 40, "ref": "main", "repo": {"id": 1, "full_name": REPOSITORY}},
        },
    }


def publish(ctx: ToolContext, *findings: AgentFinding, inline: list[str] | None = None) -> None:
    """Record ``findings`` as submitted and, unless ``inline`` says less, posted inline."""
    state = ctx.tool_state
    state.selected_mode = "Review"
    state.pr_number = PULL
    state.terminal_submission = TerminalSubmission(
        id="synthetic",
        verdict="request_changes" if findings else "approve",
        summary="Synthetic verdict.",
        findings=list(findings),
        payload_hash="synthetic",
        submitted_at="2026-03-02T00:00:00Z",
        attempt_id=state.attempt_id,
        reviewed_sha=HEAD,
    )
    posted = [item.identity() for item in findings] if inline is None else inline
    state.review = ReviewRecord(
        id=1,
        node_id="n1",
        reviewed_sha=HEAD,
        verdict=state.terminal_submission.verdict,
        inline_fingerprints=tuple(posted),
    )


def precedent_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    mode: str = "shadow",
    limit: int = 3,
    trust_tier: str = "trusted",
    fork: bool = False,
    operator_owned: bool = True,
    findings: list[AgentFinding] | None = None,
    index: bool = True,
    status: str | None = "valid",
) -> RunContext:
    """Return a finished run whose settings ask for ``mode``, with a restored index."""
    runner_temp = tmp_path / "runner-temp"
    (runner_temp / "mergecraft").mkdir(parents=True)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("RUNNER_TEMP", str(runner_temp))
    monkeypatch.delenv("MERGECRAFT_EVIDENCE_DIR", raising=False)
    monkeypatch.delenv("MERGECRAFT_HISTORY_DIR", raising=False)
    if status is None:
        monkeypatch.delenv(STATUS_ENV, raising=False)
    else:
        monkeypatch.setenv(STATUS_ENV, status)
    if index:
        build_index(restored_index(tmp_path), demo_records())
    settings = RepoSettings.model_validate(
        {"review": {"precedent": {"mode": mode, "limit": limit}}}
    )
    work = tmp_path / "work"
    work.mkdir()
    ctx = make_tool_context(work, trust_tier=cast("Any", trust_tier))
    publish(ctx, *([agent_finding(RETRY_PATH, RETRY_TEXT)] if findings is None else findings))
    return RunContext(
        settings=settings,
        tool_context=ctx,
        tool_state=ctx.tool_state,
        tmpdir=ctx.tmpdir,
        gh_event=pull_request_event(fork=fork),
        trust_tier=cast("Any", trust_tier),
        settings_snapshot_operator_owned=operator_owned,
    )


def restored_index(tmp_path: Path) -> Path:
    """Return where the review job restores the index."""
    return tmp_path / "runner-temp" / "mergecraft" / "history" / "index.sqlite3"


def artifact_path(tmp_path: Path) -> Path:
    """Return where a run in shadow mode writes its artifact."""
    return tmp_path / "runner-temp" / "mergecraft" / "precedent-shadow.json"


def read_artifact(tmp_path: Path) -> dict[str, Any]:
    """Return the artifact a run wrote."""
    target = artifact_path(tmp_path)
    assert target.is_file(), "no precedent artifact was written"
    loaded = json.loads(target.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


class _BaseConfigScm:
    """Serve one ``.mergecraft/config.yaml`` from the base commit and nothing else."""

    def __init__(self, text: str) -> None:
        self._text = text

    async def get(self, path: str, **kwargs: Any) -> dict[str, Any]:
        assert path.endswith("/contents/.mergecraft/config.yaml"), path
        assert kwargs == {"params": {"ref": "e" * 40}}
        content = base64.b64encode(self._text.encode()).decode()
        return {"type": "file", "encoding": "base64", "content": content}


def base_config_scm(text: str) -> ScmProvider:
    """Return a provider whose base commit holds ``text`` as the config."""
    return cast("ScmProvider", _BaseConfigScm(text))


__all__ = [
    "HEAD",
    "OTHER_PATH",
    "OTHER_TEXT",
    "PULL",
    "REPOSITORY",
    "STATUS_ENV",
    "agent_finding",
    "artifact_path",
    "base_config_scm",
    "finding_fingerprint",
    "module",
    "precedent_run",
    "publish",
    "pull_request_event",
    "read_artifact",
    "restored_index",
]
