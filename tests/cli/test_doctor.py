"""CC2 — ``mergecraft doctor`` environment probes (`.ignorelocal/02-cli-sources-trust-wave-plan.md`).

Authoring wave: **CC2.1** (RED). Implementation: **CC2.2**.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

from tests.support.cli_text import compact_cli_text
from typer.testing import CliRunner

from mergecraft.cli.app import app

if TYPE_CHECKING:
    from _pytest.monkeypatch import MonkeyPatch

runner = CliRunner()
_ANSI = re.compile(r"\x1b\[[0-9;]*m")

_REQUIRED_PROBE_LABELS = ("git", "provider", "analyzer", "auth", "config", "mcp")


def _plain(text: str) -> str:
    return _ANSI.sub("", text)


def _init_git_repo(tmp_path: Path) -> None:
    import subprocess

    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "doctor@test.local"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Doctor Test"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )
    (tmp_path / "README.md").write_text("probe\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "init"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )


def test_reports_git_provider_analyzer_auth_config_rows(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """Doctor prints a table row for git, provider, analyzer, auth, config, and MCP."""
    _init_git_repo(tmp_path)
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(
        app,
        ["doctor"],
        env={"NO_COLOR": "1", "TERM": "dumb"},
    )

    output = _plain(result.stdout + result.stderr).lower()
    assert result.exit_code == 0, output
    labels = list(_REQUIRED_PROBE_LABELS)
    assert labels
    for label in labels:
        assert label in output, f"missing doctor probe row for {label!r}: {output}"


def test_exits_nonzero_on_a_hard_failure(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    """A hard probe failure (unparseable config) yields a non-zero exit code."""
    _init_git_repo(tmp_path)
    cfg_dir = tmp_path / ".mergecraft"
    cfg_dir.mkdir()
    (cfg_dir / "config.yaml").write_text("not: [valid: yaml\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(
        app,
        ["doctor"],
        env={"NO_COLOR": "1", "TERM": "dumb"},
    )

    output = _plain(result.stdout + result.stderr)
    assert result.exit_code != 0, output
    assert "config" in output.lower(), output


def test_doctor_rejects_unknown_schema_version_via_migrate_config(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """Doctor validates config through ``migrate_config`` (unknown versions fail closed)."""
    _init_git_repo(tmp_path)
    cfg_dir = tmp_path / ".mergecraft"
    cfg_dir.mkdir()
    (cfg_dir / "config.yaml").write_text("schema_version: '999.0.0'\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(
        app,
        ["doctor"],
        env={"NO_COLOR": "1", "TERM": "dumb"},
    )

    output = _plain(result.stdout + result.stderr)
    assert result.exit_code != 0, output
    # Startup config validation may raise before the doctor command renders.
    # Assert the diagnostic from this invocation, not a second direct probe;
    # unrelated background stderr must not decide which assertion runs.
    diagnostic = f"{output}\n{result.exception or ''}".lower()
    assert "schema" in diagnostic or "validation" in diagnostic, diagnostic


def test_never_prints_a_credential_value(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    """Doctor reports auth presence but never echoes credential material."""
    _init_git_repo(tmp_path)
    secret = "sk-super-secret-doctor-token-abc123"
    monkeypatch.setenv("OPENAI_API_KEY", secret)
    monkeypatch.setenv("MERGECRAFT_LOGFIRE_TOKEN", "lf-doctor-secret-xyz")
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(
        app,
        ["doctor"],
        env={"NO_COLOR": "1", "TERM": "dumb"},
    )

    output = _plain(result.stdout + result.stderr)
    assert result.exit_code == 0, output
    assert secret not in output
    assert "lf-doctor-secret-xyz" not in output
    assert "auth" in output.lower()


def test_auth_probe_warns_when_secret_environment_is_empty(monkeypatch: MonkeyPatch) -> None:
    """The auth warning is stable even when the host has provider credentials."""
    from mergecraft.cli import doctor_cmd

    for key in doctor_cmd._SECRET_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)

    result = doctor_cmd._auth_probe()

    assert result.status == "warn"
    assert result.detail == "no credential env vars detected"


def test_auth_probe_reports_presence_without_secret_material(monkeypatch: MonkeyPatch) -> None:
    """A present credential changes status while its value stays out of detail."""
    from mergecraft.cli import doctor_cmd

    for key in doctor_cmd._SECRET_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    secret = "doctor-probe-secret-value"
    monkeypatch.setenv("OPENAI_API_KEY", secret)

    result = doctor_cmd._auth_probe()

    assert result.status == "ok"
    assert result.detail == "1 credential env var(s) present"
    assert secret not in result.detail


def test_doctor_mcp_probe_does_not_treat_3764_as_the_mcp_port(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """W14.2: doctor may report ephemeral / in-use, not a fixed 3764 band."""
    _init_git_repo(tmp_path)
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(
        app,
        ["doctor"],
        env={"NO_COLOR": "1", "TERM": "dumb"},
    )
    output = _plain(result.stdout + result.stderr)
    assert result.exit_code == 0, output
    assert "mcp" in output.lower()
    lowered = output.lower()
    names_fixed_port = "3764" in lowered and "ephemeral" not in lowered
    assert not names_fixed_port, output


# ── CF3.5 — the tripwire is a hard failure on the rendered table (CF-D10) ───


def test_doctor_fails_closed_when_rendered_output_would_leak_a_secret(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """A probe detail carrying a credential value aborts before the table prints.

    ``assert_output_contains_no_secrets`` existed but was never called. It now
    runs against the rendered text before printing: a leak exits
    ``CLI_CONFIGURATION_EXIT_CODE``, prints nothing of the table, and names the
    env key, never the value.
    """
    from mergecraft.cli import doctor_cmd
    from mergecraft.cli.exits import CLI_CONFIGURATION_EXIT_CODE

    _init_git_repo(tmp_path)
    secret = "doctor-leak-fixture"
    monkeypatch.setenv("OPENAI_API_KEY", secret)
    monkeypatch.chdir(tmp_path)

    leaky = doctor_cmd.ProbeResult("provider", "ok", f"token={secret}")
    monkeypatch.setattr(doctor_cmd, "run_doctor_probes", lambda _root: [leaky])

    result = runner.invoke(
        app,
        ["doctor"],
        env={"NO_COLOR": "1", "TERM": "dumb"},
    )

    output = _plain(result.stdout + result.stderr)
    diagnostic = f"{output}\n{result.exception or ''}"
    assert result.exit_code == CLI_CONFIGURATION_EXIT_CODE, diagnostic
    assert secret not in output, "the credential value was echoed"
    assert "OPENAI_API_KEY" in diagnostic, diagnostic
    assert "mergecraft doctor" not in output, f"the doctor table was printed: {output!r}"


def test_rejected_setting_value_hidden(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    from mergecraft.cli.doctor_cmd import CLI_CONFIGURATION_EXIT_CODE

    _init_git_repo(tmp_path)
    monkeypatch.chdir(tmp_path)
    config = tmp_path / ".mergecraft/config.yaml"
    config.parent.mkdir(exist_ok=True)
    for key in ("bogus_key", "models"):
        config.write_text(f"{key}: canary_value_456\n")
        result = runner.invoke(app, ["doctor"])
        assert result.exit_code == CLI_CONFIGURATION_EXIT_CODE, result.output
        assert key in result.output
        assert "canary_value_456" not in result.output
        assert "not evaluated" in result.output


def test_broken_workflow_fails(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    from mergecraft.cli.doctor_cmd import (
        CLI_CONFIGURATION_EXIT_CODE,
        DEFAULT_WORKFLOW_RELATIVE_PATH,
    )

    _init_git_repo(tmp_path)
    monkeypatch.chdir(tmp_path)
    workflow = tmp_path / DEFAULT_WORKFLOW_RELATIVE_PATH
    workflow.parent.mkdir(parents=True, exist_ok=True)
    workflow.write_text("jobs: [")
    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == CLI_CONFIGURATION_EXIT_CODE, result.output
    assert "workflow auth" in result.output


def test_unsupported_schema_version_names_key_and_reason_without_value(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """The config row names the rejected key and reason, never the value."""
    import json
    from dataclasses import asdict

    from mergecraft.cli import doctor_cmd
    from mergecraft.cli.doctor_cmd import CLI_CONFIGURATION_EXIT_CODE

    _init_git_repo(tmp_path)
    monkeypatch.chdir(tmp_path)
    config = tmp_path / ".mergecraft/config.yaml"
    config.parent.mkdir(exist_ok=True)
    canary = "CANARY-value-123"
    config.write_text(f"schema_version: '{canary}'\n", encoding="utf-8")

    result = runner.invoke(app, ["doctor"])

    output = compact_cli_text(result.stdout + result.stderr)
    assert result.exit_code == CLI_CONFIGURATION_EXIT_CODE, output
    assert canary not in output, output
    assert canary not in output.replace(" ", ""), output
    assert "schema_version" in output, output
    assert "schema" in output.lower(), output
    assert "unsupported" in output.lower() or "validation" in output.lower(), output
    probes = doctor_cmd.run_doctor_probes(tmp_path)
    rows = json.dumps([asdict(row) for row in probes])
    config_row = next(row for row in probes if row.name == "config")
    assert canary not in rows, rows
    assert "schema_version" in config_row.detail, config_row.detail
    assert "unsupported" in config_row.detail.lower(), config_row.detail
