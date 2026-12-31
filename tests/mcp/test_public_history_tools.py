"""The three history tools on the public MCP profile."""

from __future__ import annotations

import json
import socket
from typing import TYPE_CHECKING, Any

import pytest
from tests.history.query_support import (
    CACHE_FP,
    CACHE_REPLY,
    CACHE_TEXT,
    RETRY_FP,
    RETRY_PATH,
    RETRY_TEXT,
    SYNC_COMMAND,
    WEB,
    build_index,
    demo_records,
)
from tests.mcp.public_mcp_support import (
    MCP_PUBLIC_ENDPOINT,
    build_public_http_client,
    init_git_repo,
    rpc_json,
    write_minimal_config,
)

import mergecraft.mcp.public as public_mod
from mergecraft.cli.mcp_serve import build_mcp_tool_context
from mergecraft.history.query import HistoryQuery, PullRequestQuery, SimilarQuery
from mergecraft.mcp.shared import ToolClass

if TYPE_CHECKING:
    from pathlib import Path

_TOOLS = ("search_history", "get_pr_history", "similar_findings")
_CALLS: tuple[tuple[str, dict[str, Any]], ...] = (
    ("search_history", {"text": "tenant"}),
    ("get_pr_history", {"pull_number": 8}),
    ("similar_findings", {"fingerprint": RETRY_FP}),
)


@pytest.fixture(autouse=True)
def _no_override(monkeypatch: pytest.MonkeyPatch) -> None:
    """Use the index under the served workspace."""
    monkeypatch.delenv("MERGECRAFT_HISTORY_DIR", raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)


@pytest.fixture
def indexed(tmp_path: Path) -> Path:
    """Return a workspace holding the demo index."""
    build_index(tmp_path / ".mergecraft" / "history" / "index.sqlite3", demo_records())
    return tmp_path


def _rpc(root: Path, monkeypatch: pytest.MonkeyPatch, name: str, args: dict[str, Any]) -> Any:
    client, ctx = build_public_http_client(root, monkeypatch)
    _, body = rpc_json(
        client,
        MCP_PUBLIC_ENDPOINT,
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": args},
        },
        auth_token=ctx.mcp_auth_token,
    )
    return body


def _call(
    root: Path, monkeypatch: pytest.MonkeyPatch, name: str, args: dict[str, Any]
) -> dict[str, Any]:
    body = _rpc(root, monkeypatch, name, args)
    assert "result" in body, body
    payload = json.loads(body["result"]["content"][0]["text"])
    assert isinstance(payload, dict)
    return payload


def _specs(root: Path, *, trust: str | None = None) -> dict[str, Any]:
    init_git_repo(root)
    write_minimal_config(root)
    ctx = build_mcp_tool_context(cwd=root, trust_override=trust)
    return {spec.name: spec for spec in public_mod.build_public_tools(ctx)}


def test_three_tools_registered_review_read(tmp_path: Path) -> None:
    specs = _specs(tmp_path)
    assert set(_TOOLS) <= set(specs)
    assert set(_TOOLS) <= public_mod.PUBLIC_TOOL_NAMES
    assert len(specs) == 9


@pytest.mark.parametrize("name", _TOOLS)
def test_history_tools_only_read_and_say_when_not_to_use_them(tmp_path: Path, name: str) -> None:
    specs = _specs(tmp_path)
    assert name in specs, "the tool is missing"
    spec = specs[name]
    assert (spec.tool_class, spec.mutates) == (ToolClass.REVIEW_READ, False)
    assert "Do not use" in spec.description
    assert "untrusted" in spec.description


def test_schema_offers_every_field_of_the_question(tmp_path: Path) -> None:
    specs = _specs(tmp_path)
    offered = {name: set(specs[name].input_schema["properties"]) for name in _TOOLS}
    assert offered == {
        "search_history": set(HistoryQuery.model_fields),
        "get_pr_history": set(PullRequestQuery.model_fields),
        "similar_findings": set(SimilarQuery.model_fields),
    }


@pytest.mark.parametrize(
    ("name", "args"),
    [
        ("search_history", {"text": "retry", "index": "/etc/passwd"}),
        ("search_history", {"limit": 51}),
        ("search_history", {"limit": 0}),
        ("search_history", {"severity": "huge"}),
        ("search_history", {"since": "yesterday"}),
        ("get_pr_history", {}),
        ("get_pr_history", {"pull_number": 0}),
        ("get_pr_history", {"pull_number": 7, "sync": True}),
        ("similar_findings", {"fingerprint": "not a fingerprint"}),
        ("similar_findings", {"fingerprint": RETRY_FP, "limit": 51}),
    ],
)
def test_schema_rejects_unknown_property_and_out_of_range_limit(
    indexed: Path, monkeypatch: pytest.MonkeyPatch, name: str, args: dict[str, Any]
) -> None:
    body = _rpc(indexed, monkeypatch, name, args)
    assert body.get("error", {}).get("code") == -32602, body


@pytest.mark.parametrize(
    ("name", "args"),
    [
        ("search_history", {"limit": 51}),
        ("search_history", {"index": "/etc/passwd"}),
        ("get_pr_history", {"pull_number": "seven"}),
        ("get_pr_history", {}),
        ("similar_findings", {}),
    ],
)
async def test_direct_calls_are_validated_too(
    indexed: Path, name: str, args: dict[str, Any]
) -> None:
    # The in-process agent backend calls a tool without the protocol's schema check.
    specs = _specs(indexed)
    assert name in specs, "the tool is missing"
    payload = json.loads((await specs[name].execute(args)).content[0]["text"])
    assert payload["code"] == "invalid_arguments", payload
    assert "records" not in payload


def test_search_history_returns_cited_records(
    indexed: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = _call(
        indexed, monkeypatch, "search_history", {"text": "retry", "path": "src/mcp", "limit": 5}
    )
    assert "untrusted" in payload["notice"]
    records = {item["citation"]["pr_number"]: item for item in payload["records"]}
    assert set(records) == {7, 9}
    assert records[7]["citation"] == {
        "pr_number": 7,
        "pr_url": f"{WEB}/pull/7",
        "url": f"{WEB}/pull/7#discussion_r701",
        "fingerprint": RETRY_FP,
    }
    assert records[7]["untrusted_text"] == RETRY_TEXT


def test_get_pr_history_returns_rounds_in_order(
    indexed: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = _call(indexed, monkeypatch, "get_pr_history", {"pr_number": 7})
    assert [item["verdict"] for item in payload["rounds"]] == ["request_changes", "approve"]
    assert [item["outcome"] for item in payload["records"]] == ["fixed"]


def test_get_pr_history_unknown_pr(indexed: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    payload = _call(indexed, monkeypatch, "get_pr_history", {"pull_number": 404})
    assert payload["code"] == "unknown_pull_request"
    assert "404" in payload["error"]


def test_similar_findings_outcome_counts(indexed: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    payload = _call(
        indexed, monkeypatch, "similar_findings", {"path": RETRY_PATH, "text": RETRY_TEXT}
    )
    assert payload["outcome_counts"] == {"fixed": 2, "ignored": 1, "rejected": 1, "stale": 1}
    assert len(payload["records"]) == 5


@pytest.mark.parametrize(("name", "args"), _CALLS)
def test_tools_never_sync_or_call_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, args: dict[str, Any]
) -> None:
    async def refuse(*_args: object, **_kwargs: object) -> None:
        msg = "a history tool started a sync"
        raise AssertionError(msg)

    def refuse_socket(*_args: object, **_kwargs: object) -> None:
        msg = "a history tool opened a socket"
        raise AssertionError(msg)

    monkeypatch.setattr("mergecraft.history.sync.sync_history", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse_socket)
    monkeypatch.setattr("httpx.AsyncClient.send", refuse)
    payload = _call(tmp_path, monkeypatch, name, args)
    assert payload["code"] == "index_missing", payload
    assert SYNC_COMMAND in payload["error"]
    assert not (tmp_path / ".mergecraft" / "history").exists()
    build_index(tmp_path / ".mergecraft" / "history" / "index.sqlite3", demo_records())
    assert _call(tmp_path, monkeypatch, name, args)["records"]


@pytest.mark.parametrize(("name", "args"), _CALLS)
async def test_untrusted_workspace_gets_no_history(
    indexed: Path, name: str, args: dict[str, Any]
) -> None:
    specs = _specs(indexed, trust="untrusted")
    assert name in specs, "the tool is missing"
    text = (await specs[name].execute(args)).content[0]["text"]
    assert json.loads(text)["code"] == "untrusted_workspace"
    assert "tenant" not in text


_STORED = (CACHE_TEXT, CACHE_REPLY, RETRY_TEXT, CACHE_FP, "acme/demo")


def test_stored_text_absent_from_tool_descriptions(indexed: Path) -> None:
    specs = _specs(indexed)
    assert set(_TOOLS) <= set(specs)
    listed = json.dumps([specs[name].list_entry() for name in _TOOLS])
    assert [text for text in _STORED if text in listed] == []


@pytest.mark.parametrize(
    ("name", "args"),
    [
        ("get_pr_history", {"pull_number": 404}),
        ("similar_findings", {"fingerprint": "0" * 24}),
        ("similar_findings", {"fingerprint": CACHE_FP[:-1] + "x"}),
        ("search_history", {"limit": 99}),
    ],
)
async def test_stored_text_absent_from_errors(
    indexed: Path, name: str, args: dict[str, Any]
) -> None:
    specs = _specs(indexed)
    assert name in specs, "the tool is missing"
    text = (await specs[name].execute(args)).content[0]["text"]
    assert json.loads(text)["error"]
    assert [stored for stored in _STORED if stored in text] == []
