"""Blind coordinator contract on invented pull requests and scripted HTTP responses."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from evals.adjudication_pair import blank_sheet, compare_labels
from evals.campaign_hitl import WORKFLOW, CampaignHitl, HitlConfig, parse_sheet

from evals import campaign_hitl

TOKEN = "hitl_blind_" + "a" * 64
DEFINITION = Path(campaign_hitl.__file__).with_name("mergecraft-independent.json")
# What HITL advertises for its own examples/blind/review.json, and `jq -cjS . | sha256sum` prints.
PIN = {
    "id": "mergecraft-independent",
    "version": 2,
    "digest": "8089b2317afa2d135104c303a7fb48c264410945ed49c0741fb80ca7d548b568",
}
OLD_PIN = {
    "id": "mergecraft-independent",
    "version": 1,
    "digest": "341d13de95dd146874b531198585411b6c2cd1ab0cb08817b67a0bbe8ade4fec",
}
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


def refusal(status: int, code: str, message: str) -> httpx.Response:
    error = {"code": code, "message": message, "details": {}}
    return httpx.Response(status, json={"error": error})


def strict(content: bytes, *keys: str) -> dict[str, Any] | None:
    """Read a body as HITL does: one object, exactly these keys, none of them twice."""

    def once(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        if len({key for key, _ in pairs}) != len(pairs):
            raise ValueError("repeated key")
        return dict(pairs)

    try:
        body = json.loads(content, object_pairs_hook=once)
    except ValueError:
        return None
    return body if isinstance(body, dict) and body.keys() == set(keys) else None


class Server:
    """The coordinator half of HITL's blind review, with its order of refusals."""

    def __init__(self) -> None:
        self.state = "collecting"
        self.calls: list[str] = []
        self.token = TOKEN
        self.created: dict[str, Any] = {}
        self.mutations: dict[str, bytes] = {}
        self.refused: list[int] = []
        self.left = {f"case-{n:03}": CLEAN for n in range(1, 85)}
        self.left["case-001"] = BUG
        self.right = self.left | {"case-001": {"class": "defective", "locations": ["a.py:2"]}}
        self.decision: dict[str, Any] = {
            "decision": {"final": BUG, "discussion": "Both checked this line."},
            "revision": 2,
            "confirmations": dict.fromkeys(ALIASES, STAMP),
        }
        self.ids: list[str] = []
        self.opened = False
        self.meta: dict[str, Any] = {
            "features": {"blind_review_v1": True},
            "blind_workflows": [{"id": "independent", "version": 2, "digest": "0" * 64}, PIN],
        }
        self.extra: dict[str, Any] = {}
        self.fail_once = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request.url.path.split("/")[-1])
        assert b"private-canary" not in request.content
        response = self.answer(request)
        if response.status_code != 200:
            self.refused.append(response.status_code)
        return response

    def answer(self, request: httpx.Request) -> httpx.Response:
        if request.headers.get("authorization") != f"Bearer {self.token}":
            return refusal(401, "identity_required", "The token is unknown, expired or revoked.")
        path = request.url.path.removeprefix("/api/v1/")
        if path == "meta":
            return httpx.Response(200, json=self.meta)
        if path == "blind":
            return self.create(request)
        if path.split("/")[:-1] != ["blind", self.created.get("batch")]:
            return refusal(404, "not_found", "Unknown batch.")
        if request.method == "POST":
            return self.differences(request)
        if request.content:
            return refusal(422, "invalid_request", "Invalid blind review request.")
        return self.read(path.split("/")[-1])

    def record(self, request: httpx.Request) -> None:
        key = request.headers["idempotency-key"]
        assert request.headers["content-type"] == "application/json"
        assert self.mutations.setdefault(key, request.content) == request.content

    def create(self, request: httpx.Request) -> httpx.Response:
        self.record(request)
        body = strict(request.content, "run", "workflow", "reviewers", "items")
        if body is None or body["workflow"] not in self.meta["blind_workflows"]:
            return refusal(422, "invalid_request", "Invalid blind review request.")
        created = {"batch": "sample", "digest": hashlib.sha256(request.content).hexdigest()}
        if self.created not in ({}, created):
            return refusal(409, "conflict", "Review state changed or action unavailable.")
        self.created = created
        if self.fail_once:
            self.fail_once = False
            raise httpx.ReadTimeout("private-canary")
        return httpx.Response(200, json=created)

    def differences(self, request: httpx.Request) -> httpx.Response:
        self.record(request)
        # A closed action is refused before its body is read.
        if self.state != "released" or self.opened:
            return refusal(409, "conflict", "Review state changed or action unavailable.")
        body = strict(request.content, "digest", "ids")
        if body is None or len(set(body["ids"])) != len(body["ids"]):
            return refusal(422, "invalid_request", "Invalid blind review request.")
        assert body["digest"] == self.created["digest"]
        # Equal answers are accepted, so only the coordinator keeps them out.
        self.ids, self.opened = body["ids"], True
        self.state = "resolving" if self.ids else "complete"
        return httpx.Response(200, json={"unresolved": len(self.ids)})

    def read(self, route: str) -> httpx.Response:
        payload: dict[str, Any] = {}
        allowed = {"export": {"released", "resolving", "complete"}, "settlement": {"complete"}}
        if self.state not in allowed.get(route, {self.state}):
            return refusal(409, "conflict", "Review state changed or action unavailable.")
        if route == "status":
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
        elif route == "settlement":
            payload = {"decisions": dict.fromkeys(self.ids, self.decision)}
        else:
            pytest.fail("unknown HITL route")
        return httpx.Response(200, json=self.created | payload)


@pytest.fixture
def run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[CampaignHitl, Server, str]]:
    monkeypatch.setenv("HITL_BLIND_TOKEN", TOKEN)
    server = Server()
    config = HitlConfig("http://127.0.0.1:8000", "example", ALIASES, PIN["digest"])
    yield CampaignHitl(config, transport=httpx.MockTransport(server)), server, draw(tmp_path)
    # The status gate keeps the adapter from ever asking for something HITL holds back.
    assert set(server.refused) <= {401, 404}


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
    ("repo", "url"),
    [
        ("example/project1", "https://github.com/example/project2/pull/1"),
        ("example/project1", "https://github.com/other/project1/pull/1"),
        ("example/project1", "https://github.com/Example/project1/pull/1"),
        ("example/project1", "https://github.com/example/project1x/pull/1"),
        ("example/project1", "https://github.com/example/project1/pull/0"),
        ("example/project1", "https://github.com/example/project1/pull/01"),
        ("example/project1", "https://github.com/example/project1/pull/-1"),
        ("example/project1", "https://github.com/example/project1/pull/1/files"),
        ("example/project1", "https://github.com/example/project1/pull/1?w=1"),
        ("example/project1", "https://github.com/example/project1/pull/1#x"),
        ("example/project1", "https://github.com/example/project1/issues/1"),
        ("example/project1", "http://github.com/example/project1/pull/1"),
        ("example/project1", "https://www.github.com/example/project1/pull/1"),
        ("example/project1", "https://u@github.com/example/project1/pull/1"),
        ("./project1", "https://github.com/./project1/pull/1"),
        ("../project1", "https://github.com/../project1/pull/1"),
        ("example/.", "https://github.com/example/./pull/1"),
        ("example/..", "https://github.com/example/../pull/1"),
        ("example/project1/x", "https://github.com/example/project1/x/pull/1"),
    ],
)
def test_pull_url_belongs_to_repo(  # honesty: allow text-only exercises the sheet parser with mismatched addresses
    tmp_path: Path,
    repo: str,
    url: str,
) -> None:
    """HITL does not compare the two, so the sheet parser is the only check."""
    draw(tmp_path)
    old = "`example/project1` | https://github.com/example/project1/pull/1 |"
    sheet = (tmp_path / "inputs/sheet.md").read_text()
    assert sheet.count(old) == 1
    with pytest.raises(ValueError, match="invalid HITL sheet"):
        parse_sheet(sheet.replace(old, f"`{repo}` | {url} |").encode())


def test_unusual_repository_names_are_accepted(  # honesty: allow text-only exercises the sheet parser with valid unusual names
    tmp_path: Path,
) -> None:
    draw(tmp_path)
    sheet = (tmp_path / "inputs/sheet.md").read_text()
    named = sheet.replace("example/project1", "a..b/.github")
    assert parse_sheet(named.encode())[0]["data"]["repo"] == "a..b/.github"


def canonical(definition: dict[str, Any]) -> str:
    text = json.dumps(definition, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode()).hexdigest()


def test_pin_is_the_canonical_digest_of_the_own_copy(  # honesty: allow text-only hashes the shipped definition against the pin HITL prints
) -> None:
    definition = json.loads(DEFINITION.read_bytes())
    assert WORKFLOW == PIN
    assert (definition["id"], definition["version"]) == (PIN["id"], PIN["version"])
    assert canonical(definition) == PIN["digest"]
    # The hash of the file's bytes, which version 1 used, is something else.
    assert hashlib.sha256(DEFINITION.read_bytes()).hexdigest() != PIN["digest"]


@pytest.mark.parametrize("layout", ["compact", "reversed", "indented"])
def test_reformatted_definition_keeps_its_digest(  # honesty: allow text-only feeds a re-formatted definition file to the HTTP adapter
    run: tuple[CampaignHitl, Server, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    layout: str,
) -> None:
    client, server, digest = run

    def turned(value: Any) -> Any:
        if isinstance(value, dict):
            return {key: turned(value[key]) for key in reversed(value)}
        return [turned(entry) for entry in value] if isinstance(value, list) else value

    definition = json.loads(DEFINITION.read_bytes())
    text = {
        "compact": json.dumps(definition, separators=(",", ":")),
        "reversed": json.dumps(turned(definition)),
        "indented": json.dumps(definition, indent=8, ensure_ascii=False) + "\n\n",
    }[layout]
    copy = tmp_path / "definition.json"
    copy.write_text(text)
    assert copy.read_bytes() != DEFINITION.read_bytes()
    monkeypatch.setattr(campaign_hitl, "_DEFINITION", copy)
    client.check()
    assert client.advance(tmp_path, sheet_sha256=digest, slack=3)["state"] == "collecting"
    assert json.loads(next(iter(server.mutations.values())))["workflow"] == PIN


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ('"Clean"', '"Fine"'),
        ('"version": 2', '"version": 3'),
        ('"max": 256', '"max": 257'),
        ('"version": 2,', '"version": 2, "version": 2,'),
    ],
)
def test_changed_definition_is_refused(  # honesty: allow text-only feeds an altered definition file to the HTTP adapter
    run: tuple[CampaignHitl, Server, str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    old: str,
    new: str,
) -> None:
    client, server, digest = run
    text = DEFINITION.read_text()
    assert old in text
    copy = tmp_path / "definition.json"
    copy.write_text(text.replace(old, new))
    monkeypatch.setattr(campaign_hitl, "_DEFINITION", copy)
    # Even a server that offers exactly the changed definition does not help.
    changed = json.loads(copy.read_bytes())
    server.meta["blind_workflows"] = [
        {"id": changed["id"], "version": changed["version"], "digest": canonical(changed)}
    ]
    with pytest.raises(ValueError, match=r"changed HITL workflow|invalid HITL evidence"):
        client.check()
    with pytest.raises(ValueError, match="blocked"):
        client.advance(tmp_path, sheet_sha256=digest, slack=3)
    assert server.calls == []


@pytest.mark.parametrize(
    "advertised",
    [
        [],
        [PIN | {"digest": "f" * 64}],
        [OLD_PIN],
        [PIN | {"version": 1}],
        [PIN | {"version": "2"}],
        [PIN | {"id": "independent"}],
        [PIN | {"note": "extra"}],
        PIN,
        None,
    ],
)
def test_server_without_the_pinned_workflow(
    run: tuple[CampaignHitl, Server, str], tmp_path: Path, advertised: Any
) -> None:
    client, server, digest = run
    server.meta["blind_workflows"] = advertised
    with pytest.raises(ValueError, match="load and approve mergecraft-independent version 2"):
        client.check()
    with pytest.raises(ValueError, match="blocked"):
        client.advance(tmp_path, sheet_sha256=digest, slack=3)
    assert server.calls == ["meta", "meta"]


def test_old_workflow_digest_is_not_configurable() -> None:
    with pytest.raises(ValueError, match="run or workflow"):
        HitlConfig("https://example.org", "example", ALIASES, OLD_PIN["digest"])


@pytest.mark.parametrize(
    "aliases", [{"Alice": 1, "Bela": 1}, {"alice-s": 1, "Alice.S": 2}, {"Alice": 1, "TBD": 2}]
)
def test_identity(aliases: dict[str, int]) -> None:
    with pytest.raises(ValueError, match="reviewer"):
        HitlConfig("https://example.org", "example", aliases, PIN["digest"])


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
        HitlConfig(endpoint, "example", ALIASES, PIN["digest"])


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


def test_expired_credential(run: tuple[CampaignHitl, Server, str], tmp_path: Path) -> None:
    client, server, digest = run
    server.token = "hitl_blind_" + "b" * 64
    with pytest.raises(ValueError, match="credential is unknown, expired or revoked") as err:
        client.check()
    assert "load and approve" not in str(err.value)
    with pytest.raises(ValueError, match=r"blocked.*credential is unknown, expired or revoked"):
        client.advance(tmp_path, sheet_sha256=digest, slack=3)
    assert server.calls == ["meta", "meta"]
    assert server.refused == [401, 401]


@pytest.mark.parametrize(
    ("status", "message"),
    [
        (401, "credential is unknown, expired or revoked"),
        (403, "refused"),
        (404, "no access to this batch"),
        (409, "closed or conflicts"),
        (422, "did not accept the request"),
        (500, "refused"),
    ],
)
@pytest.mark.parametrize("route", ["blind", "status", "export", "differences", "settlement"])
def test_each_status_code_fails_closed(
    run: tuple[CampaignHitl, Server, str], tmp_path: Path, route: str, status: int, message: str
) -> None:
    client, server, digest = run

    def advance() -> dict[str, Any]:
        return client.advance(tmp_path, sheet_sha256=digest, slack=3)

    if route != "blind":
        advance()
    if route in {"export", "differences"}:
        server.state = "released"
    if route == "settlement":
        server.state = "released"
        advance()
        server.state = "complete"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith(f"/{route}"):
            server.calls.append("refused")
            return httpx.Response(status, text="private-canary")
        return server(request)

    client.transport = httpx.MockTransport(handler)
    with pytest.raises(ValueError, match=f"blocked.*{message}") as err:
        advance()
    assert "private-canary" not in str(err.value)
    assert TOKEN not in str(err.value)
    # Refused once and for good: no retry, no next step, nothing imported.
    assert server.calls.count("refused") == 1
    assert server.calls[-1] == "refused"
    assert not (tmp_path / "inputs/resolution.json").exists()
    client.transport = httpx.MockTransport(server)
    # The next call takes up where the refusal stopped.
    assert advance()["state"] in {"collecting", "resolving", "complete"}


def test_run_of_another_batch(run: tuple[CampaignHitl, Server, str], tmp_path: Path) -> None:
    """A token of another run sees the fixed 404 of a batch that does not exist."""
    client, server, digest = run
    client.advance(tmp_path, sheet_sha256=digest, slack=3)
    server.created = {"batch": "another", "digest": "0" * 64}
    with pytest.raises(ValueError, match=r"blocked.*no access to this batch"):
        client.advance(tmp_path, sheet_sha256=digest, slack=3)
    assert server.refused == [404]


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
        {"class": "clean", "locations": [], "hint": None},
        {"class": "clean", "locations": ["a.py:1"]},
        {"class": "defective"},
        {"class": "defective", "locations": None},
        {"class": "defective", "locations": "a.py:1"},
        {"class": "defective", "locations": [""]},
        {"class": "defective", "locations": [1]},
        {"class": "defective", "locations": ["../a.py:1"]},
        {"class": "defective", "locations": ["a.py:1\n"]},
        {"class": "defective", "locations": [f"a.py:{n}" for n in range(1, 258)]},
        {"class": ["clean"], "locations": []},
        {"locations": []},
        {},
        [],
        None,
    ],
)
def test_bad_answer(run: tuple[CampaignHitl, Server, str], tmp_path: Path, answer: Any) -> None:
    client, server, digest = run
    server.left["case-003"] = answer
    server.state = "released"
    with pytest.raises(ValueError, match="blocked"):
        client.advance(tmp_path, sheet_sha256=digest, slack=3)
    assert "differences" not in server.calls


def settle(run: tuple[CampaignHitl, Server, str], root: Path) -> dict[str, Any]:
    client, server, digest = run
    server.state = "released"
    client.advance(root, sheet_sha256=digest, slack=3)
    server.state = "complete"
    return client.advance(root, sheet_sha256=digest, slack=3)


@pytest.mark.parametrize("clean", [{"class": "clean"}, {"class": "clean", "locations": None}])
def test_empty_list_has_one_shape(  # honesty: allow text-only checks the label files written from the HTTP export
    run: tuple[CampaignHitl, Server, str], tmp_path: Path, clean: dict[str, Any]
) -> None:
    """HITL takes and returns an absent list as it was sent. It is no disagreement."""
    _, server, _ = run
    server.left["case-002"] = clean
    server.right["case-003"] = clean
    assert settle(run, tmp_path)["state"] == "complete"
    assert server.ids == ["case-001"]
    for name in ("reviewer-a.json", "reviewer-b.json"):
        cases = json.loads((tmp_path / "inputs/labels" / name).read_bytes())["cases"]
        assert [cases["case-002"], cases["case-003"]] == [CLEAN, CLEAN]


@pytest.mark.parametrize(
    "decision",
    [
        {"final": CLEAN, "discussion": "No defect."},
        {"final": {"class": "clean"}, "discussion": "No defect."},
        {"final": CLEAN, "discussion": "No defect.", "exclude_reason": ""},
        {"final": CLEAN, "discussion": "No defect.", "exclude_reason": None},
    ],
)
def test_joint_label_becomes_the_resolution(  # honesty: allow text-only checks the resolution file written from the HTTP settlement
    run: tuple[CampaignHitl, Server, str],
    tmp_path: Path,
    decision: dict[str, Any],
) -> None:
    _, server, _ = run
    server.right["case-001"] = CLEAN
    server.decision["decision"] = decision
    assert settle(run, tmp_path)["state"] == "complete"
    case = json.loads((tmp_path / "inputs/resolution.json").read_bytes())["cases"]["case-001"]
    assert (case["final"], case["discussion"]) == (CLEAN, "No defect.")
    assert "exclude_reason" not in case


@pytest.mark.parametrize(
    "decision",
    [
        {"exclude_reason": "labelling-impossible: no test covers it"},
        {
            "exclude_reason": "labelling-impossible: no test covers it",
            "final": {"class": None, "locations": []},
            "discussion": "",
        },
    ],
)
def test_unresolvable_outcome(  # honesty: allow text-only checks the exclusion file written from the HTTP settlement
    run: tuple[CampaignHitl, Server, str],
    tmp_path: Path,
    decision: dict[str, Any],
) -> None:
    _, server, _ = run
    server.decision["decision"] = decision
    gate = settle(run, tmp_path)
    assert gate["state"] == "exclusions"
    reasons = json.loads((tmp_path / "hitl/exclusions.json").read_bytes())
    assert reasons == {"case-001": "labelling-impossible: no test covers it"}
    # The sealed settlement keeps the decision as both people confirmed it.
    sealed = json.loads((tmp_path / "hitl/settlement.json").read_bytes())
    assert sealed["case-001"]["decision"] == decision


@pytest.mark.parametrize(
    "bad",
    [
        {"confirmations": {"Alice": STAMP}},
        {"confirmations": {"Alice": STAMP, "Bela": "2026-04-04"}},
        {"revision": 0},
        {"decision": {"exclude_reason": "not useful"}},
        {"decision": {"final": CLEAN, "discussion": "changed"}},
        {"decision": {"final": BUG}},
        {"decision": {"final": BUG, "discussion": " "}},
        {"decision": {"final": BUG, "discussion": "x" * 2001}},
        {"decision": {"final": BUG, "discussion": "both", "exclude_reason": "duplicate"}},
        {"decision": {"exclude_reason": "duplicate", "discussion": "both"}},
        {"decision": {"exclude_reason": "duplicate", "note": "x"}},
        {"decision": {"final": BUG | {"note": None}, "discussion": "both"}},
        {"decision": {"final": {}, "discussion": "both"}},
        {"decision": {"exclude_reason": ""}},
        {"decision": {}},
        {"decision": None},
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
