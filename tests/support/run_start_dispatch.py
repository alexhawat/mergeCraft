"""Run-start fixtures for the operator-input tests: a bound PR run and its GitHub fake.

These helpers build the same ``RunContext`` shape ``_prepare_agent_dispatch`` sees in
production, with the base commit's ``.mergecraft/`` files served by the fake contents
endpoint and the pull request's own copies written under the checkout directory.
"""

from __future__ import annotations

import base64
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, Literal

import httpx
from loguru import logger

import mergecraft.main as main_mod
from mergecraft.action import review_dispatch
from mergecraft.config.settings import RepoInfo, RepoSettings, RunContextData
from tests.support.publication import RecordingReviewGitHub, publication_ctx

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping
    from pathlib import Path

INPUT_FILES = (
    "learnings.md",
    "xrepo-learnings.md",
    "xrepo-brief.md",
    "memory.json",
    "feedback.json",
)
BASE_SHA = "a" * 40
HEAD_SHA = "b" * 40


class OperatorInputsGitHub(RecordingReviewGitHub):
    """Serve the base commit's ``.mergecraft/`` files and the PR file listing."""

    def __init__(
        self,
        *,
        base_files: Mapping[str, str] | None = None,
        listing: list[dict[str, Any]] | None = None,
        listing_error: Exception | None = None,
    ) -> None:
        super().__init__()
        self.base_files = dict(base_files or {})
        self.listing = list(listing or [])
        self.listing_error = listing_error
        self.contents_refs: list[tuple[str, str]] = []

    def _payload(self, text: str) -> dict[str, str]:
        return {
            "type": "file",
            "encoding": "base64",
            "content": base64.b64encode(text.encode()).decode(),
        }

    async def get(self, path: str, **kwargs: Any) -> Any:
        if path.endswith("/pulls/7"):
            return {"base": {"sha": BASE_SHA}, "head": {"sha": HEAD_SHA}}
        if path.endswith("/files"):
            if self.listing_error is not None:
                raise self.listing_error
            return self.listing
        if "/contents/" in path:
            name = path.rsplit("/contents/", 1)[1]
            key = name.rsplit("/", 1)[-1]
            self.contents_refs.append((name, str((kwargs.get("params") or {}).get("ref"))))
            if key in self.base_files:
                return self._payload(self.base_files[key])
            request = httpx.Request("GET", "https://api.github.test/x")
            raise httpx.HTTPStatusError(
                "404", request=request, response=httpx.Response(404, request=request)
            )
        msg = f"unexpected GitHub read: {path}"
        raise AssertionError(msg)


def pr_event() -> dict[str, Any]:
    """The bound PR event; ``base.ref`` stays out so feedback collection short-circuits."""
    return {
        "pull_request": {
            "number": 7,
            "base": {"sha": BASE_SHA},
            "head": {"sha": HEAD_SHA},
        }
    }


def write_checkout_inputs(
    root: Path,
    *,
    learnings: str = "",
    xrepo_learnings: str = "",
    xrepo_brief: str = "",
    memory: str = "",
    feedback: str = "",
) -> None:
    """Write the pull request's own ``.mergecraft/`` copies into the checkout tree."""
    mergecraft = root / ".mergecraft"
    mergecraft.mkdir(parents=True, exist_ok=True)
    for name, text in (
        ("learnings.md", learnings),
        ("xrepo-learnings.md", xrepo_learnings),
        ("xrepo-brief.md", xrepo_brief),
        ("memory.json", memory),
        ("feedback.json", feedback),
    ):
        (mergecraft / name).write_text(text, encoding="utf-8")


def dispatch_run(
    tmp_path: Path,
    *,
    github: RecordingReviewGitHub,
    trust_tier: Literal["trusted", "untrusted"],
    settings: RepoSettings | None = None,
    event: dict[str, Any] | None = None,
    xrepo: bool = False,
    operator_owned: bool = False,
) -> Any:
    """Return the ``RunContext`` ``_prepare_agent_dispatch`` consumes."""
    tool_context = publication_ctx(tmp_path, github=github, trust_tier=trust_tier)
    resolved = settings or RepoSettings()
    payload: dict[str, Any] = {"event": {"trigger": "pull_request", "headSha": HEAD_SHA}}
    if xrepo:
        payload["xrepo"] = {"read": ["demo2"], "write": []}
    return main_mod.RunContext(
        settings=resolved,
        settings_snapshot_operator_owned=operator_owned,
        tool_context=tool_context,
        tool_state=tool_context.tool_state,
        run_context=RunContextData(repo=RepoInfo(owner="acme", name="demo"), repoSettings=resolved),
        tmpdir=tool_context.tmpdir,
        agent_id="claude",
        gh_event=event if event is not None else pr_event(),
        payload=payload,
    )


@contextmanager
def run_start_env(tmp_path: Path, monkeypatch: Any) -> Iterator[Path]:
    """Chdir to the checkout and stub every side effect ``_prepare_agent_dispatch`` has."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    monkeypatch.setattr(
        review_dispatch,
        "start_mcp_http_server",
        lambda *a, **kw: ("http://local/mcp", lambda: None),
    )
    monkeypatch.setattr(review_dispatch, "start_installation", lambda *_: None)
    monkeypatch.setattr(review_dispatch, "install_bundled_skills", lambda **_: None)
    monkeypatch.setattr(review_dispatch, "_run_start_harnesses", lambda _: ["claude"])
    yield tmp_path


def captured_warnings() -> tuple[list[str], int]:
    """Add a loguru warning sink; the caller removes it with ``logger.remove(sink_id)``."""
    messages: list[str] = []
    sink_id = logger.add(
        lambda message: messages.append(message.record["message"]), level="WARNING"
    )
    return messages, sink_id


__all__ = [
    "BASE_SHA",
    "HEAD_SHA",
    "INPUT_FILES",
    "OperatorInputsGitHub",
    "captured_warnings",
    "dispatch_run",
    "pr_event",
    "run_start_env",
    "write_checkout_inputs",
]
