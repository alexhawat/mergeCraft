"""Every command reports an invalid repo config the same way.

A mistyped key can hold a credential, so its value never reaches the terminal:
not in the error line, not in a traceback and not in a log record. The walk
reads the commands from the CLI itself, so a new command is covered without
being listed here.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import typing
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from pydantic import BaseModel, ValidationError, field_validator
from tests.support.cli_text import compact_cli_text
from typer import _click
from typer.core import TyperArgument, TyperGroup
from typer.main import get_command
from typer.testing import CliRunner, Result

from mergecraft.cli.app import app
from mergecraft.cli.exits import CLI_CONFIGURATION_EXIT_CODE
from mergecraft.config.settings import RepoSettings, load_repo_settings
from mergecraft.config.validation_errors import config_error_text

CANARY = "CANARYVALUE9f3"
_UNKNOWN_KEY = f"apiKeyy: {CANARY}\n"

#: Arguments that get a command past its own argument checks, by parameter name.
#: A parameter that is not here gets a value from its type.
_ARGUMENTS = {
    "key": "model",
    "value": "openai/gpt-5",
    "model": "openai/gpt-5",
    "models": "openai/gpt-5",
    "slug": "openai/gpt-5",
    "agent": "reviewer",
    "name": "reviewer",
    "role": "reviewer",
}

#: Commands that read an invalid config and still do their work, and why.
_TOLERANT = {
    ("friend",): "the editor opens an invalid config so that it can be repaired",
}

_READS_CONFIG = {
    ("agent", "show"),
    ("agents", "list"),
    ("config", "explain"),
    ("config", "set"),
    ("config", "show"),
    ("config", "tracing"),
    ("config", "validate"),
    ("doctor",),
    ("mcp", "list"),
    ("mcp", "serve"),
    ("models", "list"),
    ("models", "show"),
    ("provider", "status"),
    ("review",),
}


def _leaves(
    command: _click.Command, ctx: _click.Context, path: tuple[str, ...] = ()
) -> typing.Iterator[tuple[tuple[str, ...], _click.Command]]:
    if not isinstance(command, TyperGroup):
        yield path, command
        return
    for name in sorted(command.commands):
        child = command.get_command(ctx, name)
        if child is None:
            pytest.fail(f"{name} is listed but cannot be resolved")
        yield from _leaves(child, _click.Context(child, parent=ctx, info_name=name), (*path, name))


def _value_for(param: Any, sample: Path) -> str:
    if param.name in _ARGUMENTS:
        return _ARGUMENTS[param.name]
    annotation = param.type_descriptor.annotation
    if typing.get_origin(annotation) is typing.Literal:
        return str(typing.get_args(annotation)[0])
    if annotation in (int, float):
        return "1"
    return str(sample) if "Path" in str(annotation) else "openai"


def _required_arguments(command: _click.Command, sample: Path) -> list[str]:
    options: list[str] = []
    positional: list[str] = []
    for param in command.params:
        if not param.required:
            continue
        value = _value_for(param, sample)
        if isinstance(param, TyperArgument):
            positional.append(value)
        else:
            options += [param.opts[0], value]
    return [*options, *positional]


def _repo(root: Path, config: str, *, local: str | None = None) -> Path:
    root.mkdir()
    (root / "sample.json").write_text("{}\n", encoding="utf-8")
    for args in (
        ["init", "-q", "-b", "main"],
        ["add", "."],
        ["-c", "user.name=T", "-c", "user.email=t@example.invalid", "commit", "-qm", "base"],
    ):
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)
    (root / ".mergecraft").mkdir()
    (root / ".mergecraft" / "config.yaml").write_text(config, encoding="utf-8")
    if local is not None:
        (root / ".mergecraft" / "config.local.yaml").write_text(local, encoding="utf-8")
    return root


def _shown(text: str) -> str:
    """Return *text* without layout or spaces, so that wrapping hides nothing."""
    return "".join(compact_cli_text(text).split())


def _raised(result: Result) -> str | None:
    """Return the name of an exception the command let escape."""
    if result.exception is None or isinstance(result.exception, SystemExit):
        return None
    return type(result.exception).__name__


@pytest.fixture
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Run commands with an empty home, git as the only tool, and no server or browser."""
    tools = tmp_path / "bin"
    tools.mkdir()
    git = shutil.which("git")
    assert git is not None
    (tools / "git").symlink_to(git)
    home = tmp_path / "home"
    home.mkdir()
    for name in list(os.environ):
        if name.startswith(("MERGECRAFT_", "GITHUB_", "GH_", "XDG_")):
            monkeypatch.delenv(name)
    monkeypatch.setenv("PATH", str(tools))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("TERM", "dumb")
    monkeypatch.setattr(uvicorn.Server, "run", lambda *_args, **_kwargs: None)
    monkeypatch.setattr("webbrowser.open", lambda *_args, **_kwargs: False)
    return tmp_path


@pytest.mark.parametrize(
    ("flags", "bad_config", "bad_key"),
    [
        ([], _UNKNOWN_KEY, "apiKeyy"),
        (["--verbose"], _UNKNOWN_KEY, "apiKeyy"),
        (["--verbose"], f"agents: {{reviewer: {{role: {CANARY}}}}}", "role"),
    ],
    ids=["plain", "verbose", "known-field"],
)
def test_no_command_prints_a_rejected_value_or_a_traceback(
    isolated: Path, monkeypatch: pytest.MonkeyPatch, flags: list[str], bad_config: str, bad_key: str
) -> None:
    """A command that rejects the config exits 30 and names the file and the key."""
    rejected: list[ValidationError] = []
    validate = RepoSettings.model_validate

    def recording(*args: Any, **kwargs: Any) -> RepoSettings:
        try:
            return validate(*args, **kwargs)
        except ValidationError as exc:
            rejected.append(exc)
            raise

    monkeypatch.setattr(RepoSettings, "model_validate", recording)
    root = get_command(app)
    readers: set[tuple[str, ...]] = set()
    problems: list[str] = []
    for index, (path, command) in enumerate(list(_leaves(root, _click.Context(root)))):
        repo = _repo(isolated / f"repo{index}", bad_config)
        monkeypatch.chdir(repo)
        rejected.clear()
        arguments = _required_arguments(command, repo / "sample.json")

        result = CliRunner().invoke(app, [*flags, *path, *arguments])

        name, output = " ".join(path), result.stdout + result.stderr
        if CANARY.lower() in _shown(output).lower():
            problems.append(f"{name}: printed the value")
        raised = _raised(result)
        if raised is not None:
            # A missing tool raises with any config; only the config's own error counts.
            (repo / ".mergecraft" / "config.yaml").write_text("{}\n", encoding="utf-8")
            if raised != _raised(CliRunner().invoke(app, [*flags, *path, *arguments])):
                problems.append(f"{name}: raised {raised}")
        if not rejected or path in _TOLERANT:
            continue
        readers.add(path)
        if result.exit_code != CLI_CONFIGURATION_EXIT_CODE:
            problems.append(f"{name}: exit {result.exit_code}")
        if bad_key not in _shown(output) or "config.yaml" not in _shown(output):
            problems.append(f"{name}: does not name the file and the key")
    assert problems == []
    assert readers >= _READS_CONFIG


@pytest.mark.parametrize(
    "argv",
    [["models", "list"], ["agents", "list"], ["review", "--dry-run"], ["mcp", "list"]],
    ids=lambda argv: argv[0],
)
def test_the_message_names_the_file_that_holds_each_key(
    isolated: Path, monkeypatch: pytest.MonkeyPatch, argv: list[str]
) -> None:
    """One line per problem: the file, the key path and the reason."""
    repo = _repo(
        isolated / "repo",
        f"analyzers:\n  bogus: {CANARY}\n",
        local=f"shell: disabled\nreview:\n  other: {CANARY}\n",
    )
    monkeypatch.chdir(repo)

    result = CliRunner().invoke(app, argv)

    lines = [line for line in result.stderr.split("\n") if "not permitted" in line]
    assert result.exit_code == CLI_CONFIGURATION_EXIT_CODE, result.output
    assert len(lines) == 2, result.stderr
    committed, overlay = sorted(lines)[::-1]
    assert "config.yaml: analyzers.bogus: " in committed
    assert "config.local.yaml: review.other: " in overlay
    assert CANARY not in _shown(result.output)


WRONG_VALUES = {
    "tracing-to": (f"tracing:\n  to: {CANARY}\n", "tracing"),
    "sandbox": (f"trust:\n  agentSandbox: {CANARY}\n", "trust.agentSandbox"),
    "telemetry": (f"enterprise:\n  telemetry: {CANARY}\n", "enterprise.telemetry"),
    "schema-version": (f"schema_version: {CANARY}\n", "schema_version"),
    "analyzers": (f"analyzers: {CANARY}\n", "analyzers"),
    "overrides": (f"analyzers:\n  overrides:\n    - {{a: {CANARY}}}\n", "analyzers.overrides"),
    "tracing": (f"tracing: [{CANARY}]\n", "tracing"),
}


@pytest.mark.parametrize("case", list(WRONG_VALUES))
@pytest.mark.parametrize("argv", [["models", "list"], ["doctor"], ["review", "--dry-run"]])
def test_a_wrong_value_is_never_repeated(
    isolated: Path, monkeypatch: pytest.MonkeyPatch, argv: list[str], case: str
) -> None:
    """A value of the wrong kind is reported by its key, whichever check refuses it."""
    config, key = WRONG_VALUES[case]
    monkeypatch.chdir(_repo(isolated / "repo", config))

    result = CliRunner().invoke(app, ["--verbose", *argv])

    shown = _shown(result.output)
    assert result.exit_code == CLI_CONFIGURATION_EXIT_CODE, result.output
    assert key in shown
    assert CANARY not in shown
    assert "Traceback" not in shown


def test_a_key_with_markup_and_control_characters_is_printed_as_text(
    isolated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(_repo(isolated / "repo", f'"[/red]\\e[2J\\nx": {CANARY}\n'))

    result = CliRunner().invoke(app, ["models", "list"])

    assert result.exit_code == CLI_CONFIGURATION_EXIT_CODE, result.output
    assert "[/red]" in result.stderr
    assert "\x1b" not in result.stderr
    assert CANARY not in _shown(result.output)


def test_the_exception_text_does_not_carry_the_value(tmp_path: Path) -> None:
    """A log record or a report that prints the exception stays free of the value."""
    repo = _repo(tmp_path / "repo", _UNKNOWN_KEY)

    with pytest.raises(ValidationError) as caught:
        load_repo_settings(root=repo)

    assert "apiKeyy" in str(caught.value)
    assert CANARY not in str(caught.value)


def test_a_rejected_setting_outside_the_config_file_names_its_group() -> None:
    """No file is blamed for a value that came from somewhere else."""

    class PortSettings(BaseModel):
        port: int

    with pytest.raises(ValidationError) as caught:
        PortSettings.model_validate({"port": CANARY})

    text = config_error_text(caught.value)
    assert text.startswith("config validation failed: PortSettings: port: Input should be")
    assert CANARY not in text


def test_a_validator_message_that_repeats_the_value_is_not_printed() -> None:
    class ModeSettings(BaseModel):
        mode: str

        @field_validator("mode")
        @classmethod
        def _refuse(cls, value: str) -> str:
            msg = f"unknown mode {value}"
            raise ValueError(msg)

    with pytest.raises(ValidationError) as caught:
        ModeSettings.model_validate({"mode": CANARY})

    text = config_error_text(caught.value)
    assert "ModeSettings: mode: value not accepted (value_error)" in text
    assert CANARY not in text


def test_a_valid_config_is_still_read(isolated: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(_repo(isolated / "repo", "shell: disabled\n"))

    result = CliRunner().invoke(app, ["models", "list"])

    assert result.exit_code == 0, result.output


def test_tracing_shorthand_stays_out_of_action_errors(
    isolated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from mergecraft import main as action
    from mergecraft.cli import gha_cmd

    repo = _repo(isolated / "repo", WRONG_VALUES["tracing-to"][0])
    with pytest.raises(ValidationError) as caught:
        load_repo_settings(root=repo)
    assert CANARY not in str(caught.value)

    async def fail_setup() -> action.MainResult:
        return await action._action_failure_result(
            action.RunContext(settings=RepoSettings()), caught.value
        )

    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setattr(action, "main", fail_setup)
    result = CliRunner().invoke(gha_cmd.app, [])
    assert "::error::" in result.output
    assert "tracing" in result.output
    assert CANARY not in result.output


def test_bad_local_schema_names_the_overlay(
    isolated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo(isolated / "repo", "{}\n", local=WRONG_VALUES["schema-version"][0])
    monkeypatch.chdir(repo)
    result = CliRunner().invoke(app, ["models", "list"])
    assert "config.local.yaml" in _shown(result.output)
    assert CANARY not in result.output


@pytest.mark.parametrize("argv", [["models", "list"], ["doctor"], ["review", "--dry-run"]])
def test_bad_schema_names_the_committed_file(
    isolated: Path, monkeypatch: pytest.MonkeyPatch, argv: list[str]
) -> None:
    monkeypatch.chdir(_repo(isolated / "repo", WRONG_VALUES["schema-version"][0]))
    result = CliRunner().invoke(app, argv)
    assert result.exit_code == CLI_CONFIGURATION_EXIT_CODE
    assert "config.yaml" in _shown(result.output)


def _bad_fields(
    schema: dict[str, Any], defs: dict[str, Any]
) -> typing.Iterator[tuple[tuple[str | int, ...], Any]]:
    """Build a minimal invalid input for each constrained path, including submodels."""
    for branch in schema.get("anyOf", [schema]):
        field = defs[branch["$ref"].split("/")[-1]] if "$ref" in branch else branch
        for key, child in field.get("properties", {}).items():
            for path, value in _bad_fields(child, defs):
                yield (key, *path), {key: value}
        if field.get("type") == "array":
            for path, value in _bad_fields(field.get("items", {}), defs):
                yield (0, *path), [value]
        elif isinstance(field.get("additionalProperties"), dict):
            for path, value in _bad_fields(field["additionalProperties"], defs):
                yield ("reviewer", *path), {"reviewer": value}
        if field.get("type") in {"object", "integer", "array"} or "enum" in field:
            yield (), CANARY


def test_constrained_settings_reject_values_without_echoing_them() -> None:
    schema = RepoSettings.model_json_schema()
    checked: set[tuple[str | int, ...]] = set()
    cases = [(path, payload) for path, payload in _bad_fields(schema, schema["$defs"]) if path]
    assert cases
    for path, payload in cases:
        with pytest.raises(ValidationError) as caught:
            RepoSettings.model_validate(payload)
        assert path in {e["loc"] for e in caught.value.errors()}
        assert CANARY.lower() not in config_error_text(caught.value).lower()
        assert CANARY.lower() not in str(caught.value).lower()
        checked.add(path)
    assert {
        ("providers", 0, "models", 0, "modelIndex"),
        ("agents", "reviewer", "budget"),
    } <= checked


_BAD_ROSTER = f"agents: {{reviewer: {{role: {CANARY}}}}}"
_BAD_INDEX = f"providers: [{{label: broken, harness: opencode, envIndex: {CANARY}}}]"
_BAD_MODEL = (
    "providers: [{label: broken, harness: opencode, envIndex: 1, "
    f"models: [{{id: m, modelIndex: {CANARY}}}]}}]"
)
_BAD_AGENTS = f"agents: [{CANARY}]"
_BAD_ENTRY = f"agents: {{reviewer: {CANARY}}}"


@pytest.mark.parametrize(
    ("config", "key", "commands"),
    [
        (
            _BAD_ROSTER,
            "role",
            [
                "agents list",
                "agent list",
                "agent-local list",
                "provider status",
                "agent show reviewer",
            ],
        ),
        (
            _BAD_INDEX,
            "envIndex",
            [
                "provider status",
                "provider add --label example --url https://example.invalid/v1 --harness opencode",
                "model list",
            ],
        ),
        (_BAD_MODEL, "modelIndex", ["model list"]),
        (_BAD_AGENTS, "agents", ["agent list", "agent-local list"]),
        (_BAD_ENTRY, "agents.reviewer", ["agent list", "agent-local list"]),
    ],
)
def test_invalid_registry_reads(
    isolated: Path, monkeypatch: pytest.MonkeyPatch, config: str, key: str, commands: list[str]
) -> None:
    repo = _repo(isolated / "repo", config)
    monkeypatch.chdir(repo)
    for command in ["config validate", *commands]:
        result = CliRunner().invoke(app, ["--verbose", *command.split()])
        assert result.exit_code == CLI_CONFIGURATION_EXIT_CODE, (command, result.exception)
        output = _shown(result.stdout + result.stderr)
        assert key in output
        assert "config.yaml" in output
        assert CANARY.lower() not in output.lower()
        assert "Traceback" not in output
        assert (repo / ".mergecraft/config.yaml").read_text(encoding="utf-8") == config


@pytest.mark.parametrize(
    "command", ["provider status", "workflow list", "tracing logfire wire-workflow"]
)
def test_bad_workflow_bytes(isolated: Path, monkeypatch: pytest.MonkeyPatch, command: str) -> None:
    repo = _repo(isolated / "repo", "{}")
    monkeypatch.chdir(repo)
    workflow = repo / ".github/workflows/mergecraft.yml"
    workflow.parent.mkdir(parents=True)
    workflow.write_bytes(CANARY.encode() + b"\xff")
    result = CliRunner().invoke(app, command.split())
    assert result.exit_code == CLI_CONFIGURATION_EXIT_CODE
    assert "mergecraft.yml" in _shown(result.output)
    assert CANARY not in _shown(result.output)
    assert "Traceback" not in result.output


def test_agent_show_without_credentials(isolated: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _repo(isolated / "repo", "{}")
    (repo / ".mergecraft/config.yaml").unlink()
    monkeypatch.chdir(repo)
    assert CliRunner().invoke(app, ["config", "validate"]).exit_code == 0
    result = CliRunner().invoke(app, ["agent", "show", "reviewer"])
    assert result.exit_code == CLI_CONFIGURATION_EXIT_CODE
    assert "credentials" in result.output
    assert "Traceback" not in result.output


@pytest.mark.parametrize("boundary", ["setup", "publication"])
@pytest.mark.parametrize("config", [_BAD_ROSTER, _BAD_AGENTS, _BAD_ENTRY, _BAD_INDEX, _BAD_MODEL])
def test_action_registry_failure(
    isolated: Path, monkeypatch: pytest.MonkeyPatch, config: str, boundary: str
) -> None:
    from mergecraft import main as action

    repo = _repo(isolated / "repo", config)
    monkeypatch.chdir(repo)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")

    async def fail_setup() -> action.MainResult:
        try:
            load_repo_settings(root=repo)
        except ValidationError as error:
            if boundary == "setup":
                raise
            return await action._action_failure_result(
                action.RunContext(settings=RepoSettings()), error
            )
        pytest.fail("invalid settings accepted")

    monkeypatch.setattr(action, "main", fail_setup)
    result = CliRunner().invoke(app, ["gha"])
    assert result.exit_code == CLI_CONFIGURATION_EXIT_CODE
    assert "::error::" in result.stdout
    assert "config.yaml" in _shown(result.output)
    assert CANARY.lower() not in _shown(result.output).lower()
    assert "Traceback" not in result.output
