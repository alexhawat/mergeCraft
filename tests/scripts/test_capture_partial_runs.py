"""A partial capture run keeps what it did not attempt; a failed cleanup fails the run.

The review of the recorded corpus found that a run selecting only some sources
or scenarios rewrote ``index.json`` from scratch, so the rows of captures that
already existed in ``--out`` were lost or turned into "not selected"; that the
GitHub scenarios could not be run without a provider; and that a Codex home
that could not be removed (it holds the key) was ignored.

Every CLI is a fake on a temporary ``PATH``, every GitHub call an
``httpx.MockTransport``, every key an obvious placeholder.
"""

from __future__ import annotations

import importlib
import json
import pathlib
import shutil
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
from tests.scripts.test_capture_external_shapes import (
    _capture,
    _env,
    _FakeGitHub,
)
from tests.scripts.test_capture_provider_setup import _calls, _fake_codex, _index, _setup

if TYPE_CHECKING:
    from types import ModuleType

    import pytest


def _script() -> ModuleType:
    """Load a fresh copy of the capture script module."""
    return importlib.reload(importlib.import_module("scripts.capture_external_shapes"))


def _row(source: str, scenario: str, reason: str | None = None) -> dict[str, Any]:
    if reason is None:
        return {"source": source, "scenario": scenario, "status": "captured"}
    return {"source": source, "scenario": scenario, "status": "not_captured", "reason": reason}


def _existing_corpus(out: Path, rows: list[dict[str, Any]]) -> None:
    """Write an earlier run's index and a directory for each of its captured rows."""
    for row in rows:
        if row["status"] == "captured":
            directory = _capture(out, row["source"], row["scenario"])
            directory.mkdir(parents=True)
            (directory / "manifest.json").write_text('{"schema": 1}\n', encoding="utf-8")
    out.mkdir(parents=True, exist_ok=True)
    (out / "index.json").write_text(
        json.dumps({"schema": 1, "captures": rows}, indent=2) + "\n", encoding="utf-8"
    )


_EARLIER: list[dict[str, Any]] = [
    _row("claude-code", "ok"),
    _row("claude-code", "rate_limit", "no CAPTURE_RATE_LIMITED_KEY_CLAUDE_CODE"),
    _row("gemini-cli", "ok"),
    _row("gemini-cli", "auth_error"),
    _row("github-rest", "review_created"),
    _row("github-rest", "review_422_mixed"),
]


def _github_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    out: Path,
    *extra: str,
    review_status: int = 200,
) -> tuple[int, _FakeGitHub]:
    module = _script()
    fake = _FakeGitHub(review_status=review_status)
    monkeypatch.setattr(
        module,
        "_make_client",
        lambda token: httpx.Client(
            base_url="https://api.github.com", transport=httpx.MockTransport(fake.handler)
        ),
    )
    monkeypatch.setenv("GH_TOKEN", "public-parser-fixture")
    _env(tmp_path / "bin", monkeypatch, tmp_path)
    code = module.main(
        [
            "--providers",
            "none",
            "--github-repo",
            "octo-scratch/sandbox-repo",
            "--out",
            str(out),
            *extra,
        ]
    )
    return code, fake


def test_a_github_only_run_keeps_every_provider_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = _script()
    out = tmp_path / "recorded"
    _existing_corpus(out, _EARLIER)

    code, _fake = _github_only(tmp_path, monkeypatch, out, "--scenarios", "review_created")

    assert code == 0
    rows = _index(out)
    changed = [
        earlier for earlier in _EARLIER if rows[(earlier["source"], earlier["scenario"])] != earlier
    ]
    assert not changed, changed
    assert rows[("github-rest", "review_created")]["status"] == "captured"
    expected = {
        (source, scenario)
        for source in module.PROVIDER_SOURCES
        for scenario in module.PROVIDER_SCENARIOS
    } | {(module.GITHUB_SOURCE, scenario) for scenario in module.GITHUB_SCENARIOS}
    assert set(rows) == expected
    new_rows = set(expected) - {(row["source"], row["scenario"]) for row in _EARLIER}
    wrong = [key for key in new_rows if rows[key].get("reason") != module.NOT_SELECTED]
    assert not wrong, [(key, rows[key]) for key in wrong]


def test_a_github_only_run_starts_no_provider_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = _script()
    out = tmp_path / "recorded"
    bin_dir, log, _out = _setup(tmp_path, monkeypatch)
    _fake_codex(bin_dir)

    code, fake = _github_only(tmp_path, monkeypatch, out)

    assert code == 0
    assert _calls(log) == []
    assert any(path.endswith("/reviews") for _method, path in fake.seen)
    assert {source for source, _scenario in _index(out)} == {
        *module.PROVIDER_SOURCES,
        module.GITHUB_SOURCE,
    }


def test_the_dry_run_of_a_github_only_run_names_no_provider(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    module = _script()

    code = module.main(
        ["--dry-run", "--providers", "none", "--github-repo", "octo-scratch/sandbox-repo"]
    )

    printed = capsys.readouterr().out
    assert code == 0
    assert printed.strip()
    checked_lines = list(printed.splitlines())
    assert checked_lines
    assert all(line.startswith("github-rest/") for line in checked_lines)


def test_a_partial_provider_run_replaces_only_what_it_attempted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = _script()
    bin_dir, _log, out = _setup(tmp_path, monkeypatch)
    _fake_codex(bin_dir)
    earlier = [
        _row("codex", "ok", "the ok run exited 1"),
        _row("codex", "auth_error"),
        _row("codex", "rate_limit", "no CAPTURE_RATE_LIMITED_KEY_CODEX"),
        _row("github-rest", "review_created"),
    ]
    _existing_corpus(out, earlier)

    code = module.main(["--providers", "codex", "--scenarios", "ok", "--out", str(out)])

    assert code == 0
    rows = _index(out)
    assert rows[("codex", "ok")]["status"] == "captured"
    assert rows[("codex", "auth_error")] == earlier[1]
    assert rows[("codex", "rate_limit")] == earlier[2]
    assert rows[("github-rest", "review_created")] == earlier[3]
    assert rows[("codex", "truncated")]["reason"] == "not selected for this run"


def test_a_captured_row_whose_directory_is_gone_is_not_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "recorded"
    _existing_corpus(out, [_row("github-rest", "review_422_mixed")])
    shutil.rmtree(_capture(out, "github-rest", "review_422_mixed"))

    code, _fake = _github_only(tmp_path, monkeypatch, out, "--scenarios", "review_created")

    assert code == 0
    row = _index(out)[("github-rest", "review_422_mixed")]
    assert row["status"] == "not_captured"
    assert row["reason"] == "not selected for this run"


def test_an_unreadable_earlier_index_refuses_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "recorded"
    out.mkdir()
    (out / "index.json").write_text("{not json", encoding="utf-8")

    code, fake = _github_only(tmp_path, monkeypatch, out)

    assert code == 2
    assert fake.seen == []
    assert (out / "index.json").read_text(encoding="utf-8") == "{not json"


# --- the Codex home --------------------------------------------------------------------


def _refuse_the_first_home_removal(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Make the first removal of a Codex home fail; return the refused paths."""
    real_rmtree = shutil.rmtree
    refused: list[str] = []

    def _refusing_rmtree(path: Any, *args: Any, **kwargs: Any) -> None:
        # The home's place depends on the platform's temp directory (the run's
        # scratch directory where Codex accepts it, a cache directory otherwise),
        # so the removal to refuse is recognised by the ``capture`` home inside it.
        # Only the first one is refused: later removals clean up after the test.
        if not refused and any(pathlib.Path(path).rglob("capture")):
            refused.append(str(path))
            raise OSError(66, "Directory not empty")
        real_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(shutil, "rmtree", _refusing_rmtree)
    return refused


def test_a_codex_home_that_cannot_be_removed_fails_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    module = _script()
    bin_dir, _log, out = _setup(tmp_path, monkeypatch)
    _fake_codex(bin_dir)
    monkeypatch.setattr(module, "CODEX_HOME_REMOVAL_SECONDS", 0.0)
    refused = _refuse_the_first_home_removal(monkeypatch)

    code = module.main(["--providers", "codex", "--scenarios", "ok", "--out", str(out)])

    assert refused
    assert code == 2
    err = capsys.readouterr().err
    assert "Codex home" in err
    assert "auth.json with the key is already gone" in err


def test_a_codex_home_still_written_to_is_removed_on_a_later_try(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    module = _script()
    bin_dir, log, out = _setup(tmp_path, monkeypatch)
    _fake_codex(bin_dir)
    monkeypatch.setattr(module, "CODEX_HOME_RETRY_SECONDS", 0.0)
    refused = _refuse_the_first_home_removal(monkeypatch)

    code = module.main(["--providers", "codex", "--scenarios", "ok", "--out", str(out)])

    assert refused
    assert code == 0
    assert _index(out)[("codex", "ok")]["status"] == "captured"
    assert "could not be removed" not in capsys.readouterr().err
    checked_calls = list(_calls(log))
    assert checked_calls
    assert not any(pathlib.Path(call["home"]).exists() for call in checked_calls)


# --- a failed re-attempt keeps a good earlier capture ----------------------------------


def _earlier_review_created(out: Path) -> dict[str, str]:
    """An earlier, intact ``review_created`` capture; return its files' text."""
    _existing_corpus(out, [_row("github-rest", "review_created")])
    directory = _capture(out, "github-rest", "review_created")
    (directory / "response.json").write_text('{"earlier": true}\n', encoding="utf-8")
    return _files(directory)


def _files(directory: Path) -> dict[str, str]:
    return {path.name: path.read_text(encoding="utf-8") for path in sorted(directory.iterdir())}


def test_a_failed_re_attempt_keeps_the_earlier_capture_and_its_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "recorded"
    before = _earlier_review_created(out)
    code, _fake = _github_only(
        tmp_path, monkeypatch, out, "--scenarios", "review_created", review_status=500
    )

    assert code == 0
    assert _index(out)[("github-rest", "review_created")] == _row("github-rest", "review_created")
    assert _files(_capture(out, "github-rest", "review_created")) == before
    err = capsys.readouterr().err
    assert "github-rest/review_created" in err
    assert "earlier capture was kept" in err


def test_a_refused_re_attempt_keeps_the_earlier_capture_and_its_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "recorded"
    before = _earlier_review_created(out)

    code, _fake = _github_only(
        tmp_path,
        monkeypatch,
        out,
        "--scenarios",
        "review_created",
        "--forbid-literal",
        "COMMENTED",
    )

    assert code == 2
    assert _index(out)[("github-rest", "review_created")] == _row("github-rest", "review_created")
    assert _files(_capture(out, "github-rest", "review_created")) == before


def test_a_write_that_fails_part_way_leaves_the_earlier_capture_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "recorded"
    before = _earlier_review_created(out)
    module = _script()
    real_write = module._write

    def _failing_write(path: Path, content: str, **kwargs: Any) -> None:
        if path.name == "manifest.json":
            raise OSError(28, "No space left on device")
        real_write(path, content, **kwargs)

    fake = _FakeGitHub()
    monkeypatch.setattr(module, "_write", _failing_write)
    monkeypatch.setattr(
        module,
        "_make_client",
        lambda token: httpx.Client(
            base_url="https://api.github.com", transport=httpx.MockTransport(fake.handler)
        ),
    )
    monkeypatch.setenv("GH_TOKEN", "public-parser-fixture")
    _env(tmp_path / "bin", monkeypatch, tmp_path)

    code = module.main(
        [
            "--providers",
            "none",
            "--github-repo",
            "octo-scratch/sandbox-repo",
            "--scenarios",
            "review_created",
            "--out",
            str(out),
        ]
    )

    assert code == 2
    assert _files(_capture(out, "github-rest", "review_created")) == before
    assert sorted(path.name for path in (out / "github-rest").iterdir()) == ["review_created"]
    assert _index(out)[("github-rest", "review_created")] == _row("github-rest", "review_created")


def test_a_failed_first_attempt_leaves_no_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "recorded"
    code, _fake = _github_only(
        tmp_path, monkeypatch, out, "--scenarios", "review_created", review_status=500
    )

    assert code == 0
    assert _index(out)[("github-rest", "review_created")]["status"] == "not_captured"
    assert not _capture(out, "github-rest", "review_created").exists()


# --- a --version that prints no version -----------------------------------------------


def test_unparsable_version_output_is_shown_and_not_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from tests.scripts.test_capture_external_shapes import _fake_cli

    module = _script()
    bin_dir = tmp_path / "bin"
    _fake_cli(bin_dir, "claude", version="licensed to zq-billing-team")
    _env(bin_dir, monkeypatch, tmp_path)
    out = tmp_path / "recorded"

    module.main(["--providers", "claude-code", "--scenarios", "ok", "--out", str(out)])

    reason = _index(out)[("claude-code", "ok")]["reason"]
    assert "zq-billing-team" not in (out / "index.json").read_text(encoding="utf-8")
    assert reason == (
        "claude --version printed no version; its output was shown to the operator "
        "on stderr and is not recorded"
    )
    assert "licensed to zq-billing-team" in capsys.readouterr().err
