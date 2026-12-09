"""The hosted page end to end: one scripted session, then the driver under node.

The test plays the session against the real hosted app (built by plan 0001),
writes every request and answer to a transcript, and runs the page modules
through ``hosted-e2e.driver.js``. The driver's fake host answers only a request
whose name and body equal a recorded one, so a page that sends anything else
fails the run.
"""

from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from tests.friend.hosted.contract_cases import CONFIG_TEXT

if TYPE_CHECKING:
    from collections.abc import Mapping

REPO = Path(__file__).resolve().parents[3]
CONTRACT = Path(__file__).resolve().parent / "contract" / "my-ci"
DRIVER = REPO / "tests" / "friend" / "js" / "hosted-e2e.driver.js"
AGENT_SET = {"kind": "agent.set", "name": "verifier", "field": "required", "value": True}


def _pipeline(effective: Mapping[str, Any], secret: str) -> list[list[dict[str, str]]]:
    """Build the chain my-ci would store for the my-ci agents it names."""
    names = ["reviewer", *(f"reviewer-{index}" for index in range(2, 20))]
    pipeline = []
    for name in names:
        if effective["origins"]["agents"].get(name) != "my-ci":
            continue
        chain = effective["config"]["agents"][name].get("modelChain") or []
        pipeline.append(
            [
                {"label": f"Slot {index + 1}", "model": model, "credential": secret}
                for index, model in enumerate(chain)
            ]
        )
    return pipeline


class Session:
    """Collects every (name, body, status, answer) the page sends."""

    def __init__(self) -> None:
        self.messages: list[dict[str, Any]] = []

    def record(self, name: str, body: Any, status: int, answer: Any) -> None:
        self.messages.append({"name": name, "body": body, "status": status, "answer": answer})

    def wildcard(self, name: str, answer: Any) -> None:
        self.messages.append({"name": name, "status": 200, "answer": answer})

    def write(self, path: Path, expected: Mapping[str, Any]) -> None:
        path.write_text(
            json.dumps({"messages": self.messages, "expected": expected}, indent=2),
            encoding="utf-8",
        )


def _play(client: Any, auth: Mapping[str, str]) -> tuple[Session, dict[str, Any]]:
    repo = json.loads((CONTRACT / "repo.json").read_text(encoding="utf-8"))
    effective = json.loads((CONTRACT / "effective.json").read_text(encoding="utf-8"))
    settings = repo["settings"]
    base_text = CONFIG_TEXT
    pipeline = _pipeline(effective, repo["secretNames"][0])
    session = Session()

    def post(name: str, path: str, body: Mapping[str, Any]) -> Any:
        response = client.post(path, json=body, headers=dict(auth))
        answer = response.json()
        session.record(name, dict(body), response.status_code, answer)
        assert response.status_code == 200, (path, response.status_code, answer)
        return answer

    session.record(
        "ready",
        {"contract": 1},
        200,
        {"contract": 1, "theme": "light", "repo": "o/r", "readOnly": False},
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
            "secretNames": repo["secretNames"],
        },
    )

    check = post("check", "/api/hosted/check", {"configText": base_text})
    session.record(
        "effective",
        {"baseText": base_text, "settings": settings, "pipeline": pipeline},
        200,
        effective,
    )
    post(
        "view",
        "/api/hosted/view",
        {
            "effective": effective,
            "settings": settings,
            "pipeline": pipeline,
            "baseIssues": check["issues"],
        },
    )

    edited = copy.deepcopy(pipeline)
    edited[0][0]["model"] = "anthropic/claude-sonnet"
    session.record(
        "effective",
        {"baseText": base_text, "settings": settings, "pipeline": edited},
        200,
        effective,
    )
    post(
        "view",
        "/api/hosted/view",
        {
            "effective": effective,
            "settings": settings,
            "pipeline": edited,
            "baseIssues": check["issues"],
        },
    )

    edit = post(
        "edit",
        "/api/hosted/edit",
        {"configText": base_text, "operations": [AGENT_SET]},
    )
    new_text = edit["configText"]
    session.record(
        "effective",
        {"baseText": new_text, "settings": settings, "pipeline": edited},
        200,
        effective,
    )
    post(
        "view",
        "/api/hosted/view",
        {
            "effective": effective,
            "settings": settings,
            "pipeline": edited,
            "baseIssues": check["issues"],
        },
    )

    slot_set = {
        "kind": "slot.set",
        "reviewer": "reviewer",
        "index": 0,
        "slot": {
            "label": "Slot 1",
            "model": "anthropic/claude-sonnet",
            "credential": repo["secretNames"][0],
        },
    }
    route = post(
        "route",
        "/api/hosted/route",
        {"operations": [slot_set, AGENT_SET], "origins": effective["origins"]},
    )
    save_edit = post(
        "edit",
        "/api/hosted/edit",
        {"configText": base_text, "operations": route["base"]},
    )
    assert save_edit["configText"] == new_text

    session.wildcard("dirty", {})
    session.wildcard("open", {})
    session.messages.append(
        {
            "name": "save-my-ci",
            "status": 409,
            "answer": {"error": {"code": "cancelled", "message": "cancelled"}},
        }
    )
    session.messages.append(
        {
            "name": "save-base",
            "status": 409,
            "answer": {"error": {"code": "cancelled", "message": "cancelled"}},
        }
    )
    expected = {
        "settings": settings,
        "pipeline": edited,
        "configText": new_text,
        "baseCommit": repo["base"]["commit"],
    }
    return session, expected


@pytest.mark.xfail(reason="green after W4", strict=True)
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
