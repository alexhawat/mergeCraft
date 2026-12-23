"""Gaps the second live capture run exposed.

A. A successful review answer (200 from the reviews endpoint, posted by an App's
   bot) is a full review object with a ``user`` block. Its sanitised form still
   matched the account check, the refusal aborted the GitHub part, and the
   ``review_422_*`` captures after it were lost.
B. When a provider's ``ok`` run fails, the index reason only said "exited 1".
   The cause the CLI reported is shown to the operator, sanitised and checked;
   the committed index records a fixed reason only, because a provider's
   message can carry account-specific text no registered literal covers.

Every value below is an invented placeholder with the form of the real one.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
import pytest
from tests.scripts.test_capture_external_shapes import (
    _capture,
    _env,
    _FakeGitHub,
    _refusal,
)
from tests.scripts.test_capture_provider_setup import _setup, _write_fake
from tests.scripts.test_capture_sanitiser import _sanitiser

if TYPE_CHECKING:
    from types import ModuleType


_SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"


def _script() -> ModuleType:
    """Load the capture script from its source file."""
    path = _SCRIPTS / "capture_external_shapes.py"
    spec = importlib.util.spec_from_file_location("capture_external_shapes", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _run_against(
    fake: _FakeGitHub,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    scenario: str,
) -> tuple[int, Path]:
    module = _script()
    monkeypatch.setattr(
        module,
        "_make_client",
        lambda token: httpx.Client(
            base_url="https://api.github.com", transport=httpx.MockTransport(fake.handler)
        ),
    )
    monkeypatch.setenv("GH_TOKEN", "public-parser-fixture")
    _env(tmp_path / "bin", monkeypatch, tmp_path)
    out = tmp_path / "recorded"
    code = module.main(
        ["--github-repo", "octo-scratch/sandbox-repo", "--scenarios", scenario, "--out", str(out)]
    )
    return code, out


_BOT_LOGIN = "capture-helper[bot]"
_BOT_SLUG = "capture-helper"
_BOT_ID = 198765432
_APP_ID = 1234567
_BOT_NODE = "BOT_kgDOC9xYz8"
_LEGACY_NODE = "MDM6Qm90MTk4NzY1NDMy"
_REVIEW_ID = 2876543210
_REVIEW_NODE = "PRR_kwDONa1b2c6rdeFG"
_COMMIT = "3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f9a0b1c2d"
_ENCODED = "capture-helper%5Bbot%5D"
_API_USER = f"https://api.github.com/users/{_ENCODED}"


def _review_object(*, owner: str = "octo-scratch", repo: str = "sandbox-repo") -> dict[str, Any]:
    """The documented shape of a created review, posted by an App's bot user."""
    html = f"https://github.com/{owner}/{repo}/pull/7#pullrequestreview-{_REVIEW_ID}"
    pull = f"https://api.github.com/repos/{owner}/{repo}/pulls/7"
    return {
        "id": _REVIEW_ID,
        "node_id": _REVIEW_NODE,
        "user": {
            "login": _BOT_LOGIN,
            "id": _BOT_ID,
            "node_id": _BOT_NODE,
            "avatar_url": f"https://avatars.githubusercontent.com/in/{_APP_ID}?v=4",
            "gravatar_id": "",
            "url": _API_USER,
            "html_url": f"https://github.com/apps/{_BOT_SLUG}",
            "followers_url": f"{_API_USER}/followers",
            "following_url": f"{_API_USER}/following{{/other_user}}",
            "gists_url": f"{_API_USER}/gists{{/gist_id}}",
            "starred_url": f"{_API_USER}/starred{{/owner}}{{/repo}}",
            "subscriptions_url": f"{_API_USER}/subscriptions",
            "organizations_url": f"{_API_USER}/orgs",
            "repos_url": f"{_API_USER}/repos",
            "events_url": f"{_API_USER}/events{{/privacy}}",
            "received_events_url": f"{_API_USER}/received_events",
            "type": "Bot",
            "user_view_type": "public",
            "site_admin": False,
        },
        "body": "capture review",
        "state": "COMMENTED",
        "html_url": html,
        "pull_request_url": pull,
        "author_association": "NONE",
        "_links": {"html": {"href": html}, "pull_request": {"href": pull}},
        "submitted_at": "2026-12-10T19:00:00Z",
        "commit_id": _COMMIT,
    }


_PRIVATE = (
    str(_BOT_ID),
    str(_APP_ID),
    str(_REVIEW_ID),
    _BOT_NODE,
    _LEGACY_NODE,
    _REVIEW_NODE,
    _BOT_SLUG,
    _COMMIT,
    "octo-scratch",
    "sandbox-repo",
)


# --- A. a successful review body ---------------------------------------------------


def test_a_created_review_object_passes_the_check() -> None:
    module = _sanitiser()

    rendered = module.sanitise_capture(_review_object()).content

    assert [value for value in _PRIVATE if value in rendered] == []


def test_a_created_review_object_keeps_its_shape() -> None:
    module = _sanitiser()

    body = json.loads(module.sanitise_capture(_review_object()).content)

    user = body["user"]
    assert set(body) == set(_review_object())
    assert set(user) == set(_review_object()["user"])
    assert "<redacted>" not in json.dumps(body)
    assert body["html_url"].startswith("https://github.com/acme/demo/pull/7#pullrequestreview-")
    assert body["_links"]["html"]["href"] == body["html_url"]
    assert user["avatar_url"].startswith("https://avatars.githubusercontent.com/in/")
    assert user["html_url"].startswith("https://github.com/apps/")
    assert user["following_url"].endswith("/following{/other_user}")
    assert user["user_view_type"] == "public"
    assert user["type"] == "Bot"
    assert body["commit_id"] != _COMMIT
    assert len(body["commit_id"]) == 40


def test_the_bot_login_and_its_url_form_share_one_placeholder() -> None:
    module = _sanitiser()

    user = json.loads(module.sanitise_capture(_review_object()).content)["user"]

    login = user["login"]
    assert login != _BOT_LOGIN
    for key in ("url", "followers_url", "repos_url", "received_events_url"):
        assert f"/users/{login}" in user[key].replace("%5Bbot%5D", "[bot]"), user[key]


@pytest.mark.parametrize(
    "residue",
    [
        f"https://avatars.githubusercontent.com/in/{_APP_ID}?v=4",
        f"https://github.com/apps/{_BOT_SLUG}",
        f"{_API_USER}/repos",
    ],
    ids=["app-avatar", "app-slug", "encoded-bot-login"],
)
def test_verify_clean_still_refuses_a_residual_app_or_bot_account(residue: str) -> None:
    module = _sanitiser()

    with pytest.raises(module.SanitisationError, match="account_id"):
        module.verify_clean(residue)


def test_review_created_and_stale_commit_record_the_review_object(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = _FakeGitHub()
    real = fake.handler

    def _handler(request: httpx.Request) -> httpx.Response:
        response = real(request)
        if request.url.path.endswith("/reviews") and response.status_code == 200:
            body = _review_object()
            body["commit_id"] = json.loads(request.content)["commit_id"]
            return httpx.Response(200, request=request, json=body)
        return response

    monkeypatch.setattr(fake, "handler", _handler)

    code, out = _run_against(fake, tmp_path, monkeypatch, "review_created,review_stale_commit")

    assert code == 0
    rendered = {
        scenario: (_capture(out, "github-rest", scenario) / "response.json").read_text(
            encoding="utf-8"
        )
        for scenario in ("review_created", "review_stale_commit")
    }
    leaks = [
        (name, value) for name, text in rendered.items() for value in _PRIVATE if value in text
    ]
    assert leaks == []


def test_one_refused_capture_does_not_lose_the_scenarios_after_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The refusal is recorded and fails the run; the later scenarios are still captured."""
    module = _script()
    fake = _FakeGitHub()
    real = fake.handler

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/reviews"):
            body = json.loads(request.content)
            comments = body["comments"]
            if len(comments) == 1 and comments[0]["line"] == 1:
                # A body the sanitiser cannot clean: it holds a forbidden literal.
                leaked = {"id": 1, "body": "made by octo-scratch"}
                return httpx.Response(200, request=request, json=leaked)
            refused = {"message": "Unprocessable Entity"}
            return _refusal(request, 422, refused)
        return real(request)

    monkeypatch.setattr(
        module,
        "_make_client",
        lambda token: httpx.Client(
            base_url="https://api.github.com", transport=httpx.MockTransport(_handler)
        ),
    )
    monkeypatch.setenv("GH_TOKEN", "public-parser-fixture")
    _env(tmp_path / "bin", monkeypatch, tmp_path)
    out = tmp_path / "recorded"

    code = module.main(
        [
            "--github-repo",
            "octo-scratch/sandbox-repo",
            "--scenarios",
            "review_created,review_422_unanchorable,review_422_mixed",
            "--out",
            str(out),
        ]
    )

    assert code != 0, "a refused capture must still fail the run"
    rows = {
        entry["scenario"]: entry
        for entry in json.loads((out / "index.json").read_text(encoding="utf-8"))["captures"]
    }
    assert rows["review_created"]["status"] == "not_captured"
    assert "refused" in rows["review_created"]["reason"]
    assert "octo-scratch" not in rows["review_created"]["reason"]
    assert not _capture(out, "github-rest", "review_created").exists()
    assert rows["review_422_unanchorable"]["status"] == "captured"
    assert rows["review_422_mixed"]["status"] == "captured"


# --- B. the cause of a failed ok run -----------------------------------------------

_FAILING_CODEX = r"""
import json, sys

if "--version" in sys.argv[1:]:
    sys.stdout.write("codex-cli " + VERSION + "\n")
    raise SystemExit(0)
sys.stdin.read()
for line in LINES:
    sys.stdout.write(json.dumps(line) + "\n")
sys.stderr.write(STDERR)
raise SystemExit(1)
"""


def _failing_codex(bin_dir: Path, *, lines: list[dict[str, Any]], stderr: str) -> None:
    from tests.scripts.test_capture_external_shapes import _pinned_versions

    _write_fake(
        bin_dir,
        "codex",
        _FAILING_CODEX,
        VERSION=_pinned_versions()["codex"],
        LINES=lines,
        STDERR=stderr,
    )


def _ok_reason(out: Path) -> str:
    rows = json.loads((out / "index.json").read_text(encoding="utf-8"))["captures"]
    row = next(row for row in rows if row["source"] == "codex" and row["scenario"] == "ok")
    assert row["status"] == "not_captured"
    reason: str = row["reason"]
    return reason


#: The fixed index reason of a failed ok run: the provider's words never reach
#: the committed index, only the operator's terminal.
_FIXED_REASON = (
    "the ok run exited 1; the cause the CLI reported was shown to the operator "
    "on stderr and is not recorded"
)


def _printed_cause(err: str) -> str:
    lines = [line for line in err.splitlines() if line.startswith("codex/ok: the CLI reported: ")]
    assert len(lines) == 1, err
    return lines[0].removeprefix("codex/ok: the CLI reported: ")


def test_the_cause_is_shown_to_the_operator_and_not_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    module = _script()
    bin_dir, _log, out = _setup(tmp_path, monkeypatch)
    _failing_codex(
        bin_dir,
        lines=[
            {"type": "thread.started", "thread_id": "5d0c7e1a-2b3c-4d5e-8f90-a1b2c3d4e5f6"},
            {"type": "error", "message": "Reconnecting... 1/5"},
            {
                "type": "error",
                "message": "Billing plan zq-tier-7 for project 314159 cannot be used; "
                "ask someone@corp.example",
            },
            {"type": "turn.failed", "error": {"message": "turn failed"}},
        ],
        stderr="2026-12-10T18:58:54Z ERROR something on stderr\n",
    )

    assert module.main(["--providers", "codex", "--scenarios", "ok", "--out", str(out)]) == 0

    assert _ok_reason(out) == _FIXED_REASON
    index_text = (out / "index.json").read_text(encoding="utf-8")
    assert "zq-tier-7" not in index_text
    assert "314159" not in index_text
    cause = _printed_cause(capsys.readouterr().err)
    assert "Billing plan zq-tier-7" in cause
    assert "Reconnecting" not in cause
    assert "someone@corp.example" not in cause
    assert "@example.invalid" in cause


def test_without_an_error_event_the_last_stderr_line_is_shown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    module = _script()
    bin_dir, _log, out = _setup(tmp_path, monkeypatch)
    _failing_codex(
        bin_dir,
        lines=[{"type": "thread.started"}],
        stderr="first line\n\x1b[31mGemini-like refusal: not a trusted directory\x1b[0m\n\n",
    )

    module.main(["--providers", "codex", "--scenarios", "ok", "--out", str(out)])

    assert _ok_reason(out) == _FIXED_REASON
    assert _printed_cause(capsys.readouterr().err) == (
        "Gemini-like refusal: not a trusted directory"
    )


def test_a_long_cause_is_cut(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    module = _script()
    bin_dir, _log, out = _setup(tmp_path, monkeypatch)
    _failing_codex(bin_dir, lines=[{"type": "error", "message": "x " * 2000}], stderr="")

    module.main(["--providers", "codex", "--scenarios", "ok", "--out", str(out)])

    cause = _printed_cause(capsys.readouterr().err)
    assert len(cause) <= 400
    assert cause.endswith("…")
    assert _ok_reason(out) == _FIXED_REASON


def test_a_cause_holding_a_registered_value_is_withheld_from_the_terminal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    module = _script()
    bin_dir, _log, out = _setup(tmp_path, monkeypatch)
    _failing_codex(
        bin_dir, lines=[{"type": "error", "message": "denied for zq-private-team"}], stderr=""
    )

    module.main(
        [
            "--providers",
            "codex",
            "--scenarios",
            "ok",
            "--out",
            str(out),
            "--forbid-literal",
            "zq-private-team",
        ]
    )

    err = capsys.readouterr().err
    assert "zq-private-team" not in err
    assert "forbidden-literal-1" in _printed_cause(err)
    assert _ok_reason(out) == _FIXED_REASON
