"""The recorded contract cases for the hosted compute API.

Every case is one request the host's proxy sends and the answer the API gives,
kept as ``contract/compute/<case>.request.json`` and
``contract/compute/<case>.answer.json``. ``make hosted-contract`` runs this
module with ``--write`` to regenerate the answer files; the tests compare the
files byte for byte.

Bytes are ``json.dumps(..., indent=2, sort_keys=True, ensure_ascii=False)`` plus
one newline. The ``meta`` answer's ``version`` is replaced by ``"<version>"`` so
a release does not change the file.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Mapping

TOKEN = "hosted-test-token"
FRAME_ANCESTOR = "http://localhost:8787"
CONTRACT_DIR = Path(__file__).resolve().parent / "contract"
VERSION_PLACEHOLDER = "<version>"

SETTINGS: dict[str, Any] = {
    "review": True,
    "failureThreshold": "major",
    "ciRequiresReview": True,
    "timeoutSeconds": 600,
    "tokenCeiling": None,
    "publishWorkflowReview": False,
    "runBotPrs": False,
}

SLOT_OPENAI = {"label": "Primary", "model": "openai/gpt-5", "credential": "OPENAI_API_KEY"}
SLOT_ANTHROPIC = {
    "label": "Backup",
    "model": "anthropic/claude-sonnet",
    "credential": "ANTHROPIC_API_KEY",
}
SLOT_TEAM_B = {
    "label": "Backup 2",
    "model": "anthropic/claude-haiku",
    "credential": "TEAM_B_API_KEY",
}
PIPELINE: list[list[dict[str, str]]] = [
    [SLOT_OPENAI],
    [SLOT_ANTHROPIC, SLOT_TEAM_B],
]

CONFIG_TEXT = """\
providers:
  - label: openai
    harness: opencode
    envIndex: 1
    models:
      - id: gpt-5
        modelIndex: 1
  - label: anthropic
    harness: opencode
    envIndex: 2
    models:
      - id: claude-sonnet
        modelIndex: 1
models:
  - openai/gpt-5
  - anthropic/claude-sonnet
agents:
  reviewer:
    role: reviewer
    modelChain:
      - openai/gpt-5
  verifier:
    role: verifier
    modelChain:
      - anthropic/claude-sonnet
"""

TWO_REVIEWER_CONFIG: dict[str, Any] = {
    "agents": {
        "reviewer": {"role": "reviewer", "modelChain": ["openai/gpt-5"]},
        "reviewer-2": {
            "role": "reviewer",
            "after": "reviewer",
            "modelChain": ["anthropic/claude-sonnet", "anthropic/claude-haiku"],
        },
    }
}

BASE_ONLY_CONFIG: dict[str, Any] = {
    "agents": {"reviewer": {"role": "reviewer", "modelChain": ["openai/gpt-5"]}},
}

BASE_REVISION = {"branch": "main", "commit": "0" * 40, "present": True}

EFFECTIVE_TWO_REVIEWERS: dict[str, Any] = {
    "config": TWO_REVIEWER_CONFIG,
    "origins": {
        "agents": {"reviewer": "my-ci", "reviewer-2": "my-ci"},
        "keys": {},
    },
    "fixed": [],
    "blockers": [],
    "secretNames": ["OPENAI_API_KEY"],
    "base": BASE_REVISION,
}

EFFECTIVE_BASE_ONLY: dict[str, Any] = {
    "config": BASE_ONLY_CONFIG,
    "origins": {"agents": {"reviewer": "base"}, "keys": {}},
    "fixed": [],
    "blockers": [],
    "secretNames": [],
    "base": BASE_REVISION,
}

EFFECTIVE_BAD: dict[str, Any] = {
    "config": BASE_ONLY_CONFIG,
    "origins": {"agents": {"ghost": "base"}, "keys": {}},
    "fixed": [],
    "blockers": [],
    "secretNames": [],
    "base": BASE_REVISION,
}

MIXED_ORIGINS: dict[str, Any] = {
    "agents": {
        "reviewer": "my-ci",
        "reviewer-2": "my-ci",
        "security": "base",
        "ghost": "fixed",
    },
    "keys": {"push": "fixed", "runBounds.tokenBudget": "my-ci", "review": "base"},
}

MIXED_OPERATIONS: list[dict[str, Any]] = [
    {"kind": "pipeline.add", "index": 1, "chain": [SLOT_ANTHROPIC]},
    {"kind": "agent.set", "name": "security", "field": "required", "value": True},
    {"kind": "slot.set", "reviewer": "reviewer", "index": 0, "slot": SLOT_OPENAI},
    {"kind": "stage.set", "path": "push", "value": "disabled"},
    {"kind": "agent.convert", "name": "security", "chain": [SLOT_OPENAI]},
    {"kind": "agent.set", "name": "ghost", "field": "required", "value": True},
    {"kind": "skipPaths.set", "value": ["docs/**"]},
    {"kind": "mystery.op"},
]

DUPLICATE_KEY_TEXT = """\
review:
  mode: advisory
review:
  mode: advisory
"""

SKIP_PATHS_TEXT = CONFIG_TEXT + "review:\n  skipWhenOnly:\n    - docs/**\n"

COMMENTED_TRUST_TEXT = """\
# pipeline for the fixture repository
trust:
  # never run the reviewer on its own output
  selfReview: "off"
  agentSandbox: dispatch

agents:
  reviewer:
    role: reviewer
    modelChain:
      - openai/gpt-5
"""

INVALID_MY_CI_SETTINGS_TEXT = """\
review: true
failureThreshold: major
ciRequiresReview: true
timeoutSeconds: 59
tokenCeiling: null
publishWorkflowReview: false
runBotPrs: false
"""


@dataclass(frozen=True)
class Case:
    """One recorded request/answer pair."""

    name: str
    method: str
    path: str
    body: Any = None
    unauthorized: bool = False


CASES: tuple[Case, ...] = (
    Case("meta", "GET", "/api/hosted/meta"),
    Case("unauthorized", "GET", "/api/hosted/meta", unauthorized=True),
    Case("check-null", "POST", "/api/hosted/check", {"configText": None}),
    Case("check-valid", "POST", "/api/hosted/check", {"configText": CONFIG_TEXT}),
    Case(
        "check-duplicate-key",
        "POST",
        "/api/hosted/check",
        {"configText": DUPLICATE_KEY_TEXT},
    ),
    Case("check-skip-paths", "POST", "/api/hosted/check", {"configText": SKIP_PATHS_TEXT}),
    Case(
        "edit-agent-set",
        "POST",
        "/api/hosted/edit",
        {
            "configText": CONFIG_TEXT,
            "operations": [
                {"kind": "agent.set", "name": "reviewer", "field": "required", "value": True}
            ],
        },
    ),
    Case(
        "edit-stage-set",
        "POST",
        "/api/hosted/edit",
        {
            "configText": CONFIG_TEXT,
            "operations": [{"kind": "stage.set", "path": "review.maxReviewRounds", "value": 2}],
        },
    ),
    Case(
        "edit-skip-paths",
        "POST",
        "/api/hosted/edit",
        {
            "configText": CONFIG_TEXT,
            "operations": [{"kind": "skipPaths.set", "value": ["docs/**"]}],
        },
    ),
    Case(
        "edit-refused",
        "POST",
        "/api/hosted/edit",
        {
            "configText": CONFIG_TEXT,
            "operations": [{"kind": "agent.create", "name": "reviewer", "role": "reviewer"}],
        },
    ),
    Case(
        "edit-trust-on-commented",
        "POST",
        "/api/hosted/edit",
        {
            "configText": COMMENTED_TRUST_TEXT,
            "operations": [
                {
                    "kind": "stage.set",
                    "path": "trust",
                    "value": {"selfReview": "on", "agentSandbox": "dispatch"},
                }
            ],
        },
    ),
    Case(
        "route-mixed",
        "POST",
        "/api/hosted/route",
        {"operations": MIXED_OPERATIONS, "origins": MIXED_ORIGINS},
    ),
    Case(
        "view-base-only",
        "POST",
        "/api/hosted/view",
        {
            "effective": EFFECTIVE_BASE_ONLY,
            "settings": SETTINGS,
            "pipeline": [],
            "baseIssues": [],
        },
    ),
    Case(
        "view-two-my-ci-reviewers",
        "POST",
        "/api/hosted/view",
        {
            "effective": EFFECTIVE_TWO_REVIEWERS,
            "settings": SETTINGS,
            "pipeline": PIPELINE,
            "baseIssues": [],
        },
    ),
    Case(
        "view-bad-effective",
        "POST",
        "/api/hosted/view",
        {
            "effective": EFFECTIVE_BAD,
            "settings": SETTINGS,
            "pipeline": [],
            "baseIssues": [],
        },
    ),
    Case("stage-schema-my-ci", "POST", "/api/hosted/stages/schema", {"id": "my-ci"}),
    Case(
        "stage-parse-my-ci-invalid",
        "POST",
        "/api/hosted/stages/parse",
        {"stage": "my-ci", "text": INVALID_MY_CI_SETTINGS_TEXT},
    ),
)


# ── contract 2 cases ─────────────────────────────────────────────────────────
#
# The shapes below come from the design spec §9: a reviewer carries ``name``,
# ``label``, ``after``, ``lens``, ``required``, ``timeoutSeconds`` and ``chain``;
# ``preview`` answers ``skip``/``pulls``/``pull``; ``compute plan`` answers
# ``levels``/``verifier``; ``compute catalog`` answers the laptop catalog plus
# ``models`` and ``templates``.

#: A reviewer with a lens that runs after the first one, in the v2 shape.
V2_PIPELINE: list[dict[str, Any]] = [
    {
        "name": "reviewer",
        "label": "Primary",
        "after": None,
        "lens": None,
        "required": True,
        "timeoutSeconds": None,
        "chain": [SLOT_OPENAI],
    },
    {
        "name": "security",
        "label": "Security",
        "after": "reviewer",
        "lens": "security",
        "required": False,
        "timeoutSeconds": 300,
        "chain": [SLOT_ANTHROPIC],
    },
    {
        "name": "reviewer-2",
        "label": "Second opinion",
        "after": None,
        "lens": None,
        "required": True,
        "timeoutSeconds": None,
        "chain": [SLOT_TEAM_B],
    },
]

#: The effective config of ``V2_PIPELINE``, as my-ci would hand it to a run:
#: ``credentialEnv`` carries my-ci's private names, never the stored ones.
V2_CONFIG: dict[str, Any] = {
    "agents": {
        "reviewer": {
            "role": "reviewer",
            "modelChain": ["openai/gpt-5"],
            "credentialEnv": ["LOCALCI_REVIEW_KEY_0_0"],
            "required": True,
        },
        "security": {
            "role": "reviewer",
            "lens": "security",
            "after": "reviewer",
            "modelChain": ["anthropic/claude-sonnet"],
            "credentialEnv": ["LOCALCI_REVIEW_KEY_1_0"],
            "required": False,
            "timeoutS": 300,
            "triggers": {"paths": ["src/**"]},
        },
        "reviewer-2": {
            "role": "reviewer",
            "modelChain": ["anthropic/claude-haiku"],
            "credentialEnv": ["LOCALCI_REVIEW_KEY_2_0"],
            "required": True,
        },
        "verifier": {"role": "verifier", "modelChain": ["anthropic/claude-sonnet"]},
    },
    "push": "disabled",
}

EFFECTIVE_V2: dict[str, Any] = {
    "config": V2_CONFIG,
    "origins": {
        "agents": {
            "reviewer": "my-ci",
            "security": "my-ci",
            "reviewer-2": "my-ci",
            "verifier": "base",
        },
        "keys": {"push": "fixed"},
    },
    "fixed": [{"key": "push", "value": "disabled", "reason": "my-ci reviews never push"}],
    "blockers": [
        {
            "code": "missing-credential",
            "message": "Missing review credential ANTHROPIC_API_KEY",
            "agent": "security",
            "slot": 0,
        },
        {
            "code": "missing-credential",
            "message": "Missing review credential TEAM_B_API_KEY",
            "agent": "reviewer-2",
            "slot": 0,
        },
    ],
    "secretNames": ["OPENAI_API_KEY"],
    "base": BASE_REVISION,
}

#: What my-ci stores about the pull request a preview is asked about.
PULL = {"author": "octocat", "labels": ["review"], "paths": [], "bot": False}

CONTRACT_2_CASES: tuple[Case, ...] = (
    Case(
        "view-shape-two",
        "POST",
        "/api/hosted/view",
        {
            "effective": EFFECTIVE_TWO_REVIEWERS,
            "settings": SETTINGS,
            "pipeline": [
                {
                    "name": "reviewer",
                    "label": "Primary",
                    "after": None,
                    "lens": None,
                    "required": True,
                    "timeoutSeconds": None,
                    "chain": [SLOT_OPENAI],
                },
                {
                    "name": "reviewer-2",
                    "label": "Backup",
                    "after": "reviewer",
                    "lens": None,
                    "required": True,
                    "timeoutSeconds": None,
                    "chain": [SLOT_ANTHROPIC, SLOT_TEAM_B],
                },
            ],
            "baseIssues": [],
        },
    ),
    Case(
        "route-pipeline-set",
        "POST",
        "/api/hosted/route",
        {
            "operations": [
                {"kind": "pipeline.set", "index": 0, "key": "required", "value": False},
                {
                    "kind": "pipeline.set",
                    "reviewer": "ghost",
                    "index": 0,
                    "key": "label",
                    "value": "Ghost",
                },
            ],
            "origins": MIXED_ORIGINS,
        },
    ),
    Case(
        "plan-two-levels",
        "POST",
        "/api/hosted/plan",
        {"effective": EFFECTIVE_V2, "pull": PULL},
    ),
    Case("catalog-init", "POST", "/api/hosted/catalog", {"configText": CONFIG_TEXT}),
    Case("catalog-null", "POST", "/api/hosted/catalog", {"configText": None}),
)


def document_bytes(payload: Any) -> bytes:
    """Return the canonical recorded bytes of one JSON document."""
    return (json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode()


def contract_bytes() -> bytes:
    """Return the recorded bytes of ``contract.json``."""
    from mergecraft.friend.hosted import CONTRACT_VERSION

    return document_bytes({"contract": CONTRACT_VERSION})


def request_payload(case: Case) -> dict[str, Any]:
    """Return the recorded request document for *case*."""
    return {"method": case.method, "path": case.path, "body": case.body}


def answer_payload(status: int, body: Any) -> dict[str, Any]:
    """Return the recorded answer document for one response."""
    return {"status": status, "body": body}


def _normalised_body(case: Case, body: Any) -> Any:
    if case.name == "meta" and isinstance(body, dict):
        return {**body, "version": VERSION_PLACEHOLDER}
    return body


def record(client: Any, cases: tuple[Case, ...] | None = None) -> dict[str, bytes]:
    """Return every recorded request and answer file for *client*.

    *cases* defaults to the contract 1 cases; the contract 2 cases are recorded
    by the same generator once the routes that answer them exist.
    """
    files: dict[str, bytes] = {"contract.json": contract_bytes()}
    for case in CASES if cases is None else cases:
        headers = {} if case.unauthorized else {"Authorization": f"Bearer {TOKEN}"}
        if case.method == "GET":
            response = client.get(case.path, headers=headers)
        else:
            response = client.post(case.path, json=case.body, headers=headers)
        body = _normalised_body(case, response.json())
        files[f"compute/{case.name}.request.json"] = document_bytes(request_payload(case))
        files[f"compute/{case.name}.answer.json"] = document_bytes(
            answer_payload(response.status_code, body)
        )
    return files


def write(files: Mapping[str, bytes], root: Path = CONTRACT_DIR) -> None:
    """Write every recorded file under *root*."""
    for relative, data in files.items():
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)


def build_client() -> Any:
    """Build a ``TestClient`` over the hosted app for the recorded cases."""
    from fastapi.testclient import TestClient

    from mergecraft.friend.hosted.server import HostedSettings, create_hosted_app

    directory = Path(tempfile.mkdtemp(prefix="hosted-contract-"))
    settings = HostedSettings(
        token=TOKEN,
        frame_ancestor=FRAME_ANCESTOR,
        socket_path=directory / "friend.sock",
        token_path=directory / "token",
    )
    return TestClient(create_hosted_app(settings), base_url="http://editor")


def main(argv: list[str] | None = None) -> int:
    """Regenerate the recorded files with ``--write``."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="write the recorded files")
    args = parser.parse_args(argv)
    client = build_client()
    files = record(client)
    # The contract 2 answers are written once every route that answers them
    # exists: a refusal recorded as an answer would pin a route's absence.
    contract_two = record(client, CONTRACT_2_CASES)
    answered = all(
        payload["status"] == 200
        for payload in (json.loads(data) for data in contract_two.values())
        if "status" in payload
    )
    if answered:
        files.update(contract_two)
    client.close()
    if args.write:
        write(files)
        print(f"wrote {len(files)} files under {CONTRACT_DIR}")
        return 0
    for name, data in sorted(files.items()):
        sys.stdout.buffer.write(f"== {name} ==\n{data.decode()}".encode())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
