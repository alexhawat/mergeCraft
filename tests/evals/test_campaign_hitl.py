"""Blind coordinator contract on invented pull requests and scripted HTTP responses."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from evals.adjudication_pair import blank_sheet, compare_labels
from evals.campaign_hitl import WORKFLOW, CampaignHitl, HitlConfig, parse_sheet

ALIASES = {"Alice": 101, "Bela": 102}
STAMP = "2026-04-04T12:00:00Z"
CLEAN = {"class": "clean", "locations": []}
BUG = {"class": "defective", "locations": ["a.py:1"]}
PATCH = "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1 +1,2 @@\n-old\n+one\n+two\n"


def draw(root: Path) -> str:
    inputs = root / "inputs"
    rows = []
    for n in range(1, 85):
        name = f"case-{n:03}"
        case = inputs / "cases" / name
        case.mkdir(parents=True)
        (case / "task.patch").write_text(PATCH)
        repo = f"example/project{n % 10}"
        url = f"https://github.com/{repo}"
        rows.append(
            {
                "case_id": name,
                "provenance": {
                    "source_repo": repo,
                    "pull_url": f"{url}/pull/{n}",
                    "base_sha": "a" * 40,
                    "head_sha": "b" * 40,
                    "licence_spdx": "MIT",
                    "licence_url": url + "/LICENSE",
                    "selected_by": "sample:private-canary",
                    "class": "clean" if n <= 42 else "defective",
                    "excluded_reason": None,
                    "fix_commit_url": None if n <= 42 else url + "/commit/" + "c" * 40,
                },
            }
        )
    cases = inputs / "cases.json"
    cases.write_text(json.dumps({"schema_version": "1.0.0", "campaign_id": "test", "cases": rows}))
    (inputs / "selection.json").write_text(
        json.dumps(
            {"samples": {key: {"size": 42, "excluded": {}} for key in ("clean", "defective")}}
        )
    )
    sheet = blank_sheet(cases, "both raters use this sheet").encode()
    (inputs / "sheet.md").write_bytes(sheet)
    return hashlib.sha256(sheet).hexdigest()


class Server:
    def __init__(self) -> None:
        self.state = "collecting"
        self.calls: list[str] = []
        self.created: dict[str, Any] = {}
        self.mutations: dict[str, bytes] = {}
        self.left = {f"case-{n:03}": CLEAN for n in range(1, 85)}
        self.left["case-001"] = BUG
        self.right = self.left | {"case-001": {"class": "defective", "locations": ["a.py:2"]}}
        self.decision: dict[str, Any] = {
            "decision": {"final": BUG, "discussion": "Both checked this line."},
            "revision": 2,
            "confirmations": dict.fromkeys(ALIASES, STAMP),
        }
        self.ids: list[str] = []
        self.meta = {"features": {"blind_review_v1": True}, "blind_workflows": [WORKFLOW]}
        self.extra: dict[str, Any] = {}
        self.fail_once = False

    def record(self, request: httpx.Request) -> None:
        key = request.headers["idempotency-key"]
        assert self.mutations.setdefault(key, request.content) == request.content

    def __call__(self, request: httpx.Request) -> httpx.Response:
        route = request.url.path.split("/")[-1]
        self.calls.append(route)
        assert b"private-canary" not in request.content
        if request.method == "POST":
            self.record(request)
        assert request.headers["authorization"].startswith("Bearer hitl_blind_")
        allowed = {"export": {"released", "resolving", "complete"}, "settlement": {"complete"}}
        assert self.state in allowed.get(route, {"collecting", "released", "resolving", "complete"})
        if route == "meta":
            return httpx.Response(200, json=self.meta)
        payload: dict[str, Any] = {}
        if route == "blind":
            self.created = {
                "batch": "sample",
                "digest": hashlib.sha256(request.content).hexdigest(),
            }
            if self.fail_once:
                self.fail_once = False
                raise httpx.ReadTimeout("private-canary")
        elif route == "status":
            waiting = self.state == "collecting"
            payload = {
                "state": self.state,
                "locked": ["Alice"] if waiting else list(ALIASES),
                "counts": {"Alice": 84, "Bela": 83 if waiting else 84},
                "unresolved": len(self.ids) if self.state == "resolving" else 0,
            } | self.extra
        elif route == "export":
            payload = {
                "slots": [
                    {"alias": alias, "finished_at": STAMP, "answers": answers}
                    for alias, answers in zip(ALIASES, [self.left, self.right], strict=True)
                ]
            }
        elif route == "differences":
            self.ids = json.loads(request.content)["ids"]
            self.state = "resolving" if self.ids else "complete"
            return httpx.Response(200, json={"unresolved": len(self.ids)})
        elif route == "settlement":
            payload = {"decisions": dict.fromkeys(self.ids, self.decision)}
        else:
            pytest.fail("unknown HITL route")
        return httpx.Response(200, json=self.created | payload)


@pytest.fixture
def run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[CampaignHitl, Server, str]:
    monkeypatch.setenv("HITL_BLIND_TOKEN", "hitl_blind_" + "a" * 64)
    server = Server()
    config = HitlConfig("http://127.0.0.1:8000", "example", ALIASES, WORKFLOW["digest"])
    return CampaignHitl(config, transport=httpx.MockTransport(server)), server, draw(tmp_path)


def test_transcript(  # honesty: allow text-only drives two releases through the HTTP transport and verifies files
    tmp_path: Path, run: tuple[CampaignHitl, Server, str]
) -> None:
    client, server, digest = run
    server.fail_once = True

    def advance() -> dict[str, Any]:
        return client.advance(tmp_path, sheet_sha256=digest, slack=3)

    assert advance()["state"] == "collecting"
    assert server.calls.count("blind") == 2
    items = json.loads(next(iter(server.mutations.values())))["items"]
    assert len(items) == 84
    assert set(items[0]["data"]) == {"repo", "pull_url", "base", "head", "licence"}
    assert "export" not in server.calls
    server.state = "released"
    assert advance()["state"] == "resolving"
    assert server.ids == ["case-001"]
    server.decision["confirmations"] = {"Alice": STAMP}
    assert advance()["state"] == "resolving"
    assert "settlement" not in server.calls
    server.decision.update(revision=3, confirmations=dict.fromkeys(ALIASES, STAMP))
    server.state = "complete"
    assert advance()["state"] == "complete"
    assert advance()["state"] == "complete"
    assert len(server.mutations) == 2
    inputs = tmp_path / "inputs"
    resolution = json.loads((inputs / "resolution.json").read_bytes())
    disputed = resolution["cases"]["case-001"]
    assert disputed["agreed_by"] == list(ALIASES)
    assert disputed["final"] == BUG
    assert disputed["discussion"] == server.decision["decision"]["discussion"]
    labels = inputs / "labels"
    template, agreement = compare_labels(
        labels / "reviewer-a.json", labels / "reviewer-b.json", slack=3
    )
    assert template["cases"]["case-001"]["final"] is None
    assert agreement == json.loads((tmp_path / "hitl/agreement.json").read_bytes())


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("github.com", "github.com.evil"),
        ("project1/pull/1", "other/pull/1"),
        ("aaaa", "xxxx"),
        ("Notes", "Extra | Notes"),
        (" | | | |", " | clean | | |"),
        ("case-001", "case-002"),
        ("MIT", "[hint]"),
    ],
)
def test_bad_sheet(  # honesty: allow text-only exercises the sheet parser with malformed inputs
    tmp_path: Path, old: str, new: str
) -> None:
    draw(tmp_path)
    sheet = (tmp_path / "inputs/sheet.md").read_text()
    with pytest.raises(ValueError, match="sheet"):
        parse_sheet(sheet.replace(old, new, 1).encode())


@pytest.mark.parametrize(
    "aliases", [{"Alice": 1, "Bela": 1}, {"alice-s": 1, "Alice.S": 2}, {"Alice": 1, "TBD": 2}]
)
def test_identity(aliases: dict[str, int]) -> None:
    with pytest.raises(ValueError, match="reviewer"):
        HitlConfig("https://example.org", "example", aliases, WORKFLOW["digest"])


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://example.org",
        "https://u:p@example.org",
        "http://localhost.evil",
        "https://example.org?q=1",
        "https://example.org/#",
        "https://example.org/api",
    ],
)
def test_endpoint(endpoint: str) -> None:
    with pytest.raises(ValueError, match="endpoint"):
        HitlConfig(endpoint, "example", ALIASES, WORKFLOW["digest"])


@pytest.mark.parametrize("status", [301, 307, 401, 404, 409, 422])
def test_no_redirect_or_error_leak(
    run: tuple[CampaignHitl, Server, str], status: int, tmp_path: Path
) -> None:
    client, server, digest = run
    paths = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        if request.url.path.endswith("meta"):
            return server(request)
        return httpx.Response(
            status, headers={"Location": "https://evil.example/"}, text="private-canary"
        )

    client.transport = httpx.MockTransport(handler)
    with pytest.raises(ValueError, match="blocked") as err:
        client.advance(tmp_path, sheet_sha256=digest, slack=3)
    assert "private-canary" not in str(err.value)
    assert paths == ["/api/v1/meta", "/api/v1/blind"]


def test_capability_and_sheet_before_upload(
    run: tuple[CampaignHitl, Server, str], tmp_path: Path
) -> None:
    client, server, digest = run
    with pytest.raises(ValueError, match="blocked"):
        client.advance(tmp_path, sheet_sha256="0" * 64, slack=3)
    del server.meta["features"]
    with pytest.raises(ValueError, match="blocked"):
        client.advance(tmp_path, sheet_sha256=digest, slack=3)
    assert server.calls == ["meta", "meta"]


@pytest.mark.parametrize(
    "extra",
    [
        {"state": "released"},
        {"answers": "private-canary"},
        {"digest": "wrong"},
        {"counts": {"Alice": 84, "Bela": 85}},
        {"locked": ["Alice", "Alice"]},
    ],
)
def test_only_count_status(
    run: tuple[CampaignHitl, Server, str], tmp_path: Path, extra: dict[str, Any]
) -> None:
    client, server, digest = run
    server.extra = extra
    with pytest.raises(ValueError, match="blocked"):
        client.advance(tmp_path, sheet_sha256=digest, slack=3)
    assert "export" not in server.calls


@pytest.mark.parametrize(
    "answer",
    [
        {"class": "defer", "locations": []},
        {"class": "defective", "locations": []},
        {"class": "defective", "locations": ["a.py:1", "a.py:1"]},
        {"class": "defective", "locations": ["a.py:3"]},
        {"class": "clean", "locations": [], "hint": "private-canary"},
    ],
)
def test_bad_answer(
    run: tuple[CampaignHitl, Server, str], tmp_path: Path, answer: dict[str, Any]
) -> None:
    client, server, digest = run
    server.left["case-003"] = answer
    server.state = "released"
    with pytest.raises(ValueError, match="blocked"):
        client.advance(tmp_path, sheet_sha256=digest, slack=3)
    assert "differences" not in server.calls


@pytest.mark.parametrize(
    "bad",
    [
        {"confirmations": {"Alice": STAMP}},
        {"confirmations": {"Alice": STAMP, "Bela": "2026-04-04"}},
        {"revision": 0},
        {"decision": {"exclude_reason": "not useful"}},
        {"decision": {"final": CLEAN, "discussion": "changed"}},
    ],
)
def test_reject_incomplete_settlement(
    run: tuple[CampaignHitl, Server, str], tmp_path: Path, bad: dict[str, Any]
) -> None:
    client, server, digest = run
    server.state = "released"
    client.advance(tmp_path, sheet_sha256=digest, slack=3)
    server.state = "complete"
    server.decision.update(bad)
    with pytest.raises(ValueError, match="blocked"):
        client.advance(tmp_path, sheet_sha256=digest, slack=3)
    assert not (tmp_path / "inputs/resolution.json").exists()


def test_unanimous_and_changed_archive(  # honesty: allow text-only checks archived bytes against the replayed response
    run: tuple[CampaignHitl, Server, str], tmp_path: Path
) -> None:
    client, server, digest = run
    server.state = "released"
    server.right = server.left.copy()
    assert client.advance(tmp_path, sheet_sha256=digest, slack=3)["state"] == "complete"
    assert server.ids == []
    path = tmp_path / "hitl/reviewer-a.json"
    assert path.stat().st_mode & 0o222 == 0
    assert path.read_bytes() == (tmp_path / "inputs/labels/reviewer-a.json").read_bytes()
    path.chmod(0o600)
    path.write_text("{}")
    with pytest.raises(ValueError, match="blocked"):
        client.advance(tmp_path, sheet_sha256=digest, slack=3)


def _exclude(run: tuple[CampaignHitl, Server, str], tmp_path: Path, n: int) -> dict[str, Any]:
    client, server, digest = run
    server.state = "released"
    for index in range(2, n + 1):
        server.right[f"case-{index:03}"] = BUG
    client.advance(tmp_path, sheet_sha256=digest, slack=3)
    server.state = "complete"
    server.decision["decision"] = {"exclude_reason": "labelling-impossible"}
    return client.advance(tmp_path, sheet_sha256=digest, slack=3)


def _exclusion(
    run: tuple[CampaignHitl, Server, str], tmp_path: Path, n: int
) -> Callable[[], dict[str, Any]]:
    client, _, digest = run
    gate = _exclude(run, tmp_path, n)
    assert gate["state"] == "exclusions"
    assert (tmp_path / "inputs/cases/case-001").exists()

    def approve() -> dict[str, Any]:
        return client.advance(
            tmp_path,
            sheet_sha256=digest,
            slack=3,
            approved_exclusions_sha256=gate["exclusions_sha256"],
        )

    return approve


def test_exclusion_limit(run: tuple[CampaignHitl, Server, str], tmp_path: Path) -> None:
    client, server, digest = run
    with pytest.raises(ValueError, match="blocked"):
        _exclude(run, tmp_path, 5)
    # Refused before the approval gate, with nothing sealed that a correction would contradict.
    assert not (tmp_path / "hitl/settlement.json").exists()
    assert not (tmp_path / "hitl/exclusions.json").exists()
    assert (tmp_path / "inputs/cases/case-001").exists()
    assert not (tmp_path / "inputs/resolution.json").exists()
    server.decision["decision"] = {"final": BUG, "discussion": "Settled after all."}
    assert client.advance(tmp_path, sheet_sha256=digest, slack=3)["state"] == "complete"


def test_approved_exclusion(  # honesty: allow text-only checks the applied exclusion in the resulting case file
    run: tuple[CampaignHitl, Server, str], tmp_path: Path
) -> None:
    approve = _exclusion(run, tmp_path, 1)
    assert approve()["state"] == "complete"
    assert approve()["state"] == "complete"
    assert not (tmp_path / "inputs/cases/case-001").exists()
    assert len(json.loads((tmp_path / "inputs/labels/reviewer-a.json").read_bytes())["cases"]) == 83
    assert len(json.loads((tmp_path / "hitl/reviewer-a.json").read_bytes())["cases"]) == 84


def test_stall_and_restart(  # honesty: allow text-only resumes the HTTP adapter from saved receipts
    run: tuple[CampaignHitl, Server, str], tmp_path: Path
) -> None:
    client, server, digest = run
    assert client.advance(tmp_path, sheet_sha256=digest, slack=3)["state"] == "collecting"
    progress = tmp_path / "hitl/progress.json"
    progress.write_text(json.dumps(json.loads(progress.read_bytes()) | {"since": 0}))
    assert (
        client.advance(tmp_path, sheet_sha256=digest, slack=3)["alert"] == "HITL progress stalled"
    )
    assert "alert" not in client.advance(tmp_path, sheet_sha256=digest, slack=3)
    with pytest.raises(ValueError, match="blocked"):
        client.advance(tmp_path, sheet_sha256=digest, slack=2)
    assert server.calls.count("blind") == 1
    assert "export" not in server.calls


def test_exclusion_rebuilds_after_interrupted_swap(  # honesty: allow text-only interrupts the real directory swap and checks both archives
    run: tuple[CampaignHitl, Server, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    approve = _exclusion(run, tmp_path, 1)
    inputs = tmp_path / "inputs"
    original = tmp_path / "hitl/original"
    rename = Path.rename

    def crash(path: Path, target: Path) -> Path:
        if target == inputs:
            raise KeyboardInterrupt
        return rename(path, target)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", crash)
        with pytest.raises(KeyboardInterrupt):
            approve()
    assert original.is_dir()
    assert not inputs.exists()
    assert approve()["state"] == "complete"
    assert (original / "cases/case-001").is_dir()
    assert not (inputs / "cases/case-001").exists()
    assert len(json.loads((inputs / "labels/reviewer-a.json").read_bytes())["cases"]) == 83
    assert len(json.loads((tmp_path / "hitl/reviewer-a.json").read_bytes())["cases"]) == 84
    assert approve()["state"] == "complete"
