"""Artifact layout, redaction-on-write, and app-process cleanup on every path."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

import pytest

from mergecraft.redaction_sentinel import REDACTION_SENTINEL
from tests.verify.fake_driver import FakeBrowserDriver
from tests.verify.support import (
    CANARY_TOKEN,
    SECRET_ENV_NAME,
    import_verify,
    make_input,
    require_symbol,
)


def _run() -> Any:
    return require_symbol(import_verify("runner"), "run_verify_behavior")


def _layout() -> Any:
    return require_symbol(import_verify("artifacts"), "resolve_artifacts_dir")


def test_issue_artifacts_land_under_repro(tmp_path: Path) -> None:
    resolve = _layout()
    path = resolve(root=tmp_path, issue=61, mode="reproduce")
    expected = tmp_path / ".mergecraft" / "artifacts" / "issues" / "61" / "repro"
    assert path == expected


def test_pr_artifacts_land_under_verify(tmp_path: Path) -> None:
    resolve = _layout()
    path = resolve(root=tmp_path, pr=42, mode="verify")
    expected = tmp_path / ".mergecraft" / "artifacts" / "prs" / "42" / "verify"
    assert path == expected


def test_manual_artifacts_land_under_timestamp(tmp_path: Path) -> None:
    resolve = _layout()
    path = resolve(root=tmp_path, timestamp="20260918T000000Z", mode="verify")
    expected = tmp_path / ".mergecraft" / "artifacts" / "manual" / "20260918T000000Z"
    assert path == expected


async def test_artifacts_are_redacted_before_write(tmp_path: Path) -> None:
    """A console line containing a secret-shaped token is redacted on disk."""
    fake = FakeBrowserDriver(
        console=[{"level": "error", "text": f"auth token={CANARY_TOKEN}"}],
    )
    artifacts_dir = tmp_path / ".mergecraft" / "artifacts" / "manual" / "redact"
    run = _run()
    report = await run(
        make_input(artifacts_dir=str(artifacts_dir), mode="verify", credential_env_names=[]),
        driver=fake,
        offline=True,
    )
    written = list(artifacts_dir.rglob("*"))
    assert written
    written_files = [path for path in written if path.is_file()]
    assert written_files
    for path in written_files:
        text = path.read_text(encoding="utf-8", errors="replace")
        assert CANARY_TOKEN not in text
    dumped = report.model_dump_json()
    assert CANARY_TOKEN not in dumped
    assert REDACTION_SENTINEL in dumped or all(
        CANARY_TOKEN not in path.read_text(encoding="utf-8", errors="replace")
        for path in written
        if path.is_file()
    )


@pytest.mark.parametrize("strategy", ["env", "manual", "mock"])
async def test_auth_suppresses_screenshots(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    strategy: str,
) -> None:
    """Authenticated runs skip screenshots until pixel redaction exists."""
    fake = FakeBrowserDriver()
    artifacts_dir = tmp_path / "out"
    run = _run()
    credential_env_names: list[str] = []
    if strategy == "env":
        monkeypatch.setenv(SECRET_ENV_NAME, CANARY_TOKEN)
        credential_env_names = [SECRET_ENV_NAME]
    report = await run(
        make_input(
            artifacts_dir=str(artifacts_dir),
            auth={"strategy": strategy},
            credential_env_names=credential_env_names,
        ),
        driver=fake,
        offline=True,
    )
    assert fake.last_screenshot is None
    assert not any(call[0] == "screenshot" for call in fake.calls)
    assert report.artifacts.screenshots == []
    assert not (artifacts_dir / "screenshot.png").exists()


async def test_mock_auth_viewport_secret_suppresses_screenshot(tmp_path: Path) -> None:
    """mock auth with credential-shaped page text must not write screenshot.png."""
    fake = FakeBrowserDriver(page_text=f"signed in as {CANARY_TOKEN}")
    artifacts_dir = tmp_path / "out"
    run = _run()
    report = await run(
        make_input(
            artifacts_dir=str(artifacts_dir),
            auth={"strategy": "mock"},
            credential_env_names=[],
            actions=[{"action": "fill", "selector": "#password", "text": CANARY_TOKEN}],
        ),
        driver=fake,
        offline=True,
    )
    assert fake.last_screenshot is None
    assert not any(call[0] == "screenshot" for call in fake.calls)
    assert report.artifacts.screenshots == []
    assert not (artifacts_dir / "screenshot.png").exists()
    assert CANARY_TOKEN not in report.model_dump_json()


async def test_run_without_artifacts_dir_writes_no_screenshot_to_cwd(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without ``--artifacts-dir``, do not leave ``screenshot.png`` in the checkout."""
    monkeypatch.chdir(tmp_path)
    fake = FakeBrowserDriver(page_text="ok page")
    run = _run()
    report = await run(
        make_input(
            artifacts_dir="",
            base_url="http://127.0.0.1:8765/",
            credential_env_names=[],
        ),
        driver=fake,
        offline=True,
    )
    assert not (tmp_path / "screenshot.png").exists()
    assert not any(call[0] == "screenshot" for call in fake.calls)
    assert report.artifacts.screenshots == []


async def test_no_raw_browser_log_is_written_wholesale(tmp_path: Path) -> None:
    raw = ("CDP " + CANARY_TOKEN + "\n") * 5000
    fake = FakeBrowserDriver(console=[{"level": "debug", "text": raw}])
    artifacts_dir = tmp_path / "arts"
    run = _run()
    await run(
        make_input(artifacts_dir=str(artifacts_dir), credential_env_names=[]),
        driver=fake,
        offline=True,
    )
    written_files = [path for path in artifacts_dir.rglob("*") if path.is_file()]
    assert written_files
    for path in written_files:
        data = path.read_bytes()
        assert CANARY_TOKEN.encode() not in data
        assert len(data) < len(raw.encode())


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


@pytest.mark.parametrize("outcome", ["success", "failure", "blocked"])
async def test_app_process_is_terminated_on_every_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    outcome: str,
) -> None:
    """Success, failure, and blocked all reap the started app — no orphan.

    The pid comes from the runner's own spawn, not from a file the child writes:
    the runner reaps as soon as the fake driver returns, which can be before a
    freshly started interpreter has run a single line.
    """
    runner = import_verify("runner")
    start_app = require_symbol(runner, "_start_app")
    started: list[int] = []

    async def recording_start_app(command: str, *, cwd: Path) -> Any:
        proc = await start_app(command, cwd=cwd)
        started.append(proc.pid)
        return proc

    monkeypatch.setattr(runner, "_start_app", recording_start_app)
    script = tmp_path / "hold.py"
    script.write_text("import time\ntime.sleep(45)\n", encoding="utf-8")
    command = f"{sys.executable} {script}"
    url = "http://127.0.0.1:1/blocked" if outcome == "blocked" else "http://127.0.0.1:8765/"
    fake = FakeBrowserDriver(
        page_text="ok" if outcome == "success" else "mismatch",
        unreachable_urls={url} if outcome == "blocked" else set(),
    )
    run = _run()
    await run(
        make_input(
            startup_command=command,
            base_url=url,
            mode="verify",
            credential_env_names=[],
        ),
        driver=fake,
        offline=True,
    )
    # An unreachable URL is only discovered after the command has started.
    assert len(started) == 1, "the runner must start the app exactly once"
    assert not _alive(started[0])
