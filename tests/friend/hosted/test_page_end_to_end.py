"""The hosted page end to end: one scripted session, then the driver under node.

The test plays the session against the real hosted app, writes every request and
answer to a transcript, and runs the page modules through
``hosted-e2e.driver.js``. The driver's fake host answers a request by its name and,
where the body is pinned, only when the body equals the recorded one; a page that
sends an unrecorded request fails the run.

The session covers contract 2: the catalog, a template with a credential name per
slot, two reviewers set to run in parallel, a preview that reads my-ci's skip
reason and a plan, and a real try.

Marked RED for the wave that adds the page controls.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Any

from tests.friend.hosted.contract_cases import CONFIG_TEXT

if TYPE_CHECKING:
    from collections.abc import Mapping

REPO = Path(__file__).resolve().parents[3]
CONTRACT = Path(__file__).resolve().parent / "contract" / "my-ci"
DRIVER = REPO / "tests" / "friend" / "js" / "hosted-e2e.driver.js"
PULL_NUMBER = 41
# The `pull` of my-ci's preview reply carries no paths (my-ci spec §9); the page adds
# `paths: []` when it asks `compute plan`.
PULL = {"author": "octocat", "labels": ["review"], "bot": False}
PLAN_PULL = {**PULL, "paths": []}
EXPECTED_RUN = "run-7"
# The simulated successful retry needs both reviewer keys in load and effective.
STORED_NAMES = ["OPENAI_API_KEY", "ANTHROPIC_API_KEY"]


def _effective(base: Mapping[str, Any]) -> dict[str, Any]:
    """The effective config my-ci would hand a run for the two reviewers."""
    return {
        "config": {
            "agents": {
                "reviewer": {"role": "reviewer", "modelChain": ["openai/gpt-5"]},
                "reviewer-2": {
                    "role": "reviewer",
                    "after": "reviewer",
                    "modelChain": ["anthropic/claude-sonnet"],
                },
                "verifier": {"role": "verifier", "modelChain": ["anthropic/claude-sonnet"]},
            },
            "push": "disabled",
        },
        "origins": {
            "agents": {"reviewer": "my-ci", "reviewer-2": "my-ci", "verifier": "base"},
            "keys": {"push": "fixed"},
        },
        "fixed": [{"key": "push", "value": "disabled", "reason": "my-ci reviews never push"}],
        "blockers": [],
        "secretNames": STORED_NAMES,
        # ``Effective.base`` has exactly branch, commit and present; the load
        # reply's ``base`` carries a fourth key, ``error``.
        "base": {key: base[key] for key in ("branch", "commit", "present")},
    }


def _pipeline() -> list[dict[str, Any]]:
    """The shape 2 pipeline my-ci stores for the two reviewers."""
    return [
        {
            "name": "reviewer",
            "label": "Primary",
            "after": None,
            "lens": None,
            "required": True,
            "timeoutSeconds": None,
            "chain": [
                {"label": "Primary", "model": "openai/gpt-5", "credential": "OPENAI_API_KEY"}
            ],
        },
        {
            "name": "reviewer-2",
            "label": "Second",
            "after": "reviewer",
            "lens": None,
            "required": True,
            "timeoutSeconds": None,
            "chain": [
                {
                    "label": "Primary",
                    "model": "anthropic/claude-sonnet",
                    "credential": "ANTHROPIC_API_KEY",
                }
            ],
        },
    ]


class Session:
    """Collects every (name, body, status, answer) the page sends."""

    def __init__(self) -> None:
        self.messages: list[dict[str, Any]] = []

    def record(self, name: str, body: Any, status: int, answer: Any) -> None:
        self.messages.append({"name": name, "body": body, "status": status, "answer": answer})

    def wildcard(self, name: str, answer: Any) -> None:
        self.messages.append({"name": name, "status": 200, "answer": answer})

    def refusal(self, name: str, code: str) -> None:
        self.messages.append(
            {"name": name, "status": 409, "answer": {"error": {"code": code, "message": code}}}
        )

    def write(self, path: Path, expected: Mapping[str, Any]) -> None:
        path.write_text(
            json.dumps({"messages": self.messages, "expected": expected}, indent=2),
            encoding="utf-8",
        )


def _play(client: Any, auth: Mapping[str, str]) -> tuple[Session, dict[str, Any]]:
    repo = json.loads((CONTRACT / "repo.json").read_text(encoding="utf-8"))
    settings = repo["settings"]
    base_text = CONFIG_TEXT
    effective = _effective(repo["base"])
    pipeline = _pipeline()
    session = Session()

    def ask(path: str, body: Mapping[str, Any]) -> Any:
        response = client.post(path, json=body, headers=dict(auth))
        answer = response.json()
        assert response.status_code == 200, (path, response.status_code, answer)
        return answer

    def post(name: str, path: str, body: Mapping[str, Any]) -> Any:
        answer = ask(path, body)
        session.record(name, dict(body), 200, answer)
        return answer

    from mergecraft.friend.hosted import CONTRACT_VERSION

    contract = CONTRACT_VERSION
    session.record(
        "ready",
        {"contract": contract},
        200,
        {"contract": contract, "theme": "light", "repo": "o/r", "readOnly": False},
    )
    session.record(
        "load",
        {},
        200,
        {
            "settings": settings,
            "pipeline": pipeline,
            "revision": repo["revision"],
            "baseText": base_text,
            "base": repo["base"],
            "secretNames": STORED_NAMES,
        },
    )
    check = post("check", "/api/hosted/check", {"configText": base_text})
    post("catalog", "/api/hosted/catalog", {"configText": base_text})
    session.wildcard("effective", effective)
    session.wildcard(
        "view",
        ask(
            "/api/hosted/view",
            {
                "effective": effective,
                "settings": settings,
                "pipeline": pipeline,
                "baseIssues": check["issues"],
            },
        ),
    )
    session.wildcard(
        "edit",
        {"configText": base_text, "diff": "", "issues": [], "commentWarnings": []},
    )
    session.wildcard("route", {"base": [], "myCi": [], "refused": []})
    session.wildcard(
        "preview",
        {
            "skip": None,
            "pulls": [
                {
                    "number": PULL_NUMBER,
                    "title": "Add the panel",
                    "author": "octocat",
                    "labels": ["review"],
                },
                {
                    "number": 42,
                    "title": "Bump a dependency",
                    "author": "dependabot[bot]",
                    "labels": ["dependencies"],
                },
            ],
            "pull": dict(PULL),
        },
    )
    post("plan", "/api/hosted/plan", {"effective": effective, "pull": dict(PLAN_PULL)})
    session.record("try", {"pull": PULL_NUMBER}, 200, {"run": EXPECTED_RUN})
    session.wildcard("open", {})
    session.wildcard("dirty", {})
    session.wildcard("save-my-ci", {"revision": "rev-2"})
    session.refusal("save-base", "cancelled")
    expected = {
        "settings": settings,
        "configText": base_text,
        "baseCommit": repo["base"]["commit"],
        "run": EXPECTED_RUN,
    }
    return session, expected


def test_the_hosted_page_plays_the_recorded_session_end_to_end(
    hosted_client: Any, hosted_auth: dict[str, str], tmp_path: Path
) -> None:
    session, expected = _play(hosted_client, hosted_auth)
    transcript = tmp_path / "transcript.json"
    session.write(transcript, expected)

    node = shutil.which("node")
    assert node is not None, "node 20 or newer is required to run the hosted page"
    environment = {**os.environ, "FRIEND_HOSTED_TRANSCRIPT": str(transcript)}
    result = subprocess.run(
        [node, "--test", str(DRIVER)],
        cwd=REPO,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
