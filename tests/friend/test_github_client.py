"""The ``gh`` client (D1, D2): fixed argv, status parsing, no token of its own."""

from __future__ import annotations

import inspect
import subprocess
from typing import Any

import pytest


def _client() -> Any:
    from mergecraft.friend.github import GhCliClient

    return GhCliClient()


def _completed(stdout: str, *, code: int = 0) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(["gh"], code, stdout=stdout, stderr="")


def test_argv_is_fixed_and_has_no_shell(monkeypatch: pytest.MonkeyPatch) -> None:
    import mergecraft.friend.github as github

    captured: dict[str, Any] = {}

    def fake_run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        captured["argv"] = argv
        captured["kwargs"] = kwargs
        return _completed('HTTP/2.0 201 Created\r\n\r\n{"sha": "abc"}')

    monkeypatch.setattr(github.subprocess, "run", fake_run)
    status, payload = _client().api(
        "POST",
        "repos/alex/sample/git/refs",
        body={"ref": "refs/heads/mergecraft/friend-1234abcd", "sha": "abc"},
    )

    assert status == 201
    assert payload == {"sha": "abc"}
    argv = captured["argv"]
    assert argv[:5] == ["gh", "api", "--method", "POST", "repos/alex/sample/git/refs"]
    assert "--include" in argv
    assert "shell" not in captured["kwargs"]
    assert captured["kwargs"]["input"] == (
        '{"ref": "refs/heads/mergecraft/friend-1234abcd", "sha": "abc"}'
    )
    assert captured["kwargs"]["timeout"] == 30


def test_status_and_json_are_parsed(monkeypatch: pytest.MonkeyPatch) -> None:
    import mergecraft.friend.github as github

    monkeypatch.setattr(
        github.subprocess,
        "run",
        lambda argv, **kwargs: _completed(
            'HTTP/2.0 404 Not Found\r\n\r\n{"message": "Not Found"}', code=1
        ),
    )
    status, payload = _client().api("GET", "repos/alex/sample/contents/missing.yaml")
    assert status == 404
    assert payload == {"message": "Not Found"}


def test_missing_gh_is_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    import mergecraft.friend.github as github

    def missing(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError("gh")

    monkeypatch.setattr(github.subprocess, "run", missing)
    client = _client()
    assert client.available() is False
    assert client.api("GET", "user") == (0, None)


def test_timeout_is_status_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    import mergecraft.friend.github as github

    def slow(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(argv, 30)

    monkeypatch.setattr(github.subprocess, "run", slow)
    assert _client().api("GET", "user") == (0, None)


@pytest.mark.parametrize(
    ("owner", "name"),
    [
        ("../x", "sample"),
        ("alex", "sample/other"),
        ("alex", "sample?tab=readme"),
        ("", "sample"),
        ("alex", ""),
    ],
)
def test_bad_owner_or_name_is_rejected_before_any_call(
    monkeypatch: pytest.MonkeyPatch, owner: str, name: str
) -> None:
    import mergecraft.friend.github as github

    calls: list[list[str]] = []

    def recording(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(list(argv))
        return _completed("HTTP/2.0 200 OK\r\n\r\n{}")

    monkeypatch.setattr(github.subprocess, "run", recording)
    with pytest.raises(ValueError, match="name"):
        github.check_owner_name(owner, name)
    assert calls == []


def test_a_good_owner_and_name_are_accepted() -> None:
    from mergecraft.friend.github import check_owner_name

    check_owner_name("Alex_Hawat", "mergeCraft.js")
    check_owner_name("a", "b")


def test_no_token_is_read_or_logged(monkeypatch: pytest.MonkeyPatch) -> None:
    import mergecraft.friend.github as github

    source = inspect.getsource(github)
    assert "GH_TOKEN" not in source
    assert "GITHUB_TOKEN" not in source
    assert "Authorization" not in source

    lines: list[str] = []
    from loguru import logger

    sink = logger.add(lambda message: lines.append(str(message)), level="DEBUG")
    try:
        monkeypatch.setattr(
            github.subprocess,
            "run",
            lambda argv, **kwargs: _completed("HTTP/2.0 200 OK\r\n\r\n{}"),
        )
        _client().api("GET", "repos/alex/sample")
        logger.debug("capture is live")
    finally:
        logger.remove(sink)
    assert lines
    assert "capture is live" in lines[-1]
    assert all("Authorization" not in line for line in lines)
