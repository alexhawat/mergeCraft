"""#786 / #803 — ``mergecraft jev enable|disable|status|set``."""

from __future__ import annotations

import base64
import json
from typing import TYPE_CHECKING

import pytest
import yaml
from dotenv import dotenv_values
from tests.support.credential_names import name
from typer.testing import CliRunner

from mergecraft.cli import jev_cmd
from mergecraft.cli.app import app
from mergecraft.cli.jev_cmd import apply_jev_enabled_on_default_branch, patch_jev_enabled_yaml

if TYPE_CHECKING:
    from pathlib import Path

runner = CliRunner()
_DUMB_ENV = {"NO_COLOR": "1", "TERM": "dumb"}


def _write_config(tmp_path: Path, body: str) -> Path:
    cfg_dir = tmp_path / ".mergecraft"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    path = cfg_dir / "config.yaml"
    path.write_text(body, encoding="utf-8")
    return path


def test_enable_writes_only_the_enabled_key(tmp_path: Path) -> None:
    """Defaults must keep coming from JevSettings, never get frozen into the file."""
    config = _write_config(tmp_path, "models:\n  - anthropic/claude-sonnet\n")

    result = runner.invoke(app, ["jev", "enable", "--cwd", str(tmp_path)])

    assert result.exit_code == 0, result.output
    loaded = yaml.safe_load(config.read_text(encoding="utf-8"))
    assert loaded["jev"] == {"enabled": True}
    # None of the default block's other keys (model, budgetTokens, packs,
    # thresholds) were serialised into the consumer's config.
    assert "model" not in loaded["jev"]
    assert "budgetTokens" not in loaded["jev"]
    assert "packs" not in loaded["jev"]
    assert "thresholds" not in loaded["jev"]


def test_enable_preserves_other_already_present_jev_keys(tmp_path: Path) -> None:
    config = _write_config(
        tmp_path,
        "jev:\n  enabled: false\n  budgetTokens: 100000\n",
    )

    result = runner.invoke(app, ["jev", "enable", "--cwd", str(tmp_path)])

    assert result.exit_code == 0, result.output
    loaded = yaml.safe_load(config.read_text(encoding="utf-8"))
    assert loaded["jev"]["enabled"] is True
    assert loaded["jev"]["budgetTokens"] == 100000


def test_disable_writes_only_the_enabled_key(tmp_path: Path) -> None:
    config = _write_config(tmp_path, "jev:\n  enabled: true\n")

    result = runner.invoke(app, ["jev", "disable", "--cwd", str(tmp_path)])

    assert result.exit_code == 0, result.output
    loaded = yaml.safe_load(config.read_text(encoding="utf-8"))
    assert loaded["jev"]["enabled"] is False


def test_enable_preserves_yaml_comments(tmp_path: Path) -> None:
    config = _write_config(
        tmp_path,
        "# do not strip this\nmodels:\n  - anthropic/claude-sonnet\n",
    )

    result = runner.invoke(app, ["jev", "enable", "--cwd", str(tmp_path)])

    assert result.exit_code == 0, result.output
    text = config.read_text(encoding="utf-8")
    assert "# do not strip this" in text
    assert "enabled: true" in text


def test_set_rejects_a_floating_model_alias_before_writing(tmp_path: Path) -> None:
    config = _write_config(tmp_path, "jev:\n  enabled: true\n")
    before = config.read_text(encoding="utf-8")

    result = runner.invoke(app, ["jev", "set", "model", "jev-latest", "--cwd", str(tmp_path)])

    assert result.exit_code != 0
    collapsed = " ".join(result.output.split())
    assert "floating alias" in collapsed or "pinned" in collapsed
    # Refused before writing — the file is untouched.
    assert config.read_text(encoding="utf-8") == before


def test_set_rejects_a_non_positive_budget_before_writing(tmp_path: Path) -> None:
    config = _write_config(tmp_path, "jev:\n  enabled: true\n")
    before = config.read_text(encoding="utf-8")

    result = runner.invoke(app, ["jev", "set", "budgetTokens", "0", "--cwd", str(tmp_path)])

    assert result.exit_code != 0
    assert config.read_text(encoding="utf-8") == before


def test_set_writes_a_valid_nested_pack_value(tmp_path: Path) -> None:
    config = _write_config(tmp_path, "jev:\n  enabled: true\n")

    result = runner.invoke(app, ["jev", "set", "packs.unit/v1", "false", "--cwd", str(tmp_path)])

    assert result.exit_code == 0, result.output
    loaded = yaml.safe_load(config.read_text(encoding="utf-8"))
    assert loaded["jev"]["packs"]["unit/v1"] is False
    assert loaded["jev"]["enabled"] is True


def test_set_writes_a_threshold_for_one_decision_model(tmp_path: Path) -> None:
    """Model ids and threshold names both contain dots (#1645)."""
    config = _write_config(
        tmp_path,
        "jev:\n  thresholdsByModel:\n    jev-1.13.0:\n      unit/v1.likely: 0.7\n",
    )

    result = runner.invoke(
        app,
        [
            "jev",
            "set",
            "thresholdsByModel.jev-1.13.0.unit/v1.certain",
            "0.95",
            "--cwd",
            str(tmp_path),
        ],
    )

    assert result.exit_code == 0, result.output
    loaded = yaml.safe_load(config.read_text(encoding="utf-8"))
    assert loaded["jev"] == {
        "thresholdsByModel": {"jev-1.13.0": {"unit/v1.likely": 0.7, "unit/v1.certain": 0.95}}
    }


@pytest.mark.parametrize(
    ("key", "value"),
    [
        pytest.param("thresholdsByModel.jev-1.13.0.unit/v1.certain", "1.5", id="out-of-range"),
        pytest.param("thresholdsByModel.jev-1.13.0.unit/v1.certian", "0.9", id="unknown-name"),
        pytest.param("thresholdsByModel.jev-latest.unit/v1.certain", "0.9", id="floating-alias"),
        pytest.param("thresholdsByModel.unit/v1.certain", "0.9", id="no-model"),
        pytest.param("thresholdsByModel.jev-1.13.0", "0.9", id="no-name"),
        pytest.param("thresholdsByModel", "0.9", id="bare-key"),
    ],
)
def test_set_refuses_an_invalid_model_threshold_before_writing(
    tmp_path: Path, key: str, value: str
) -> None:
    config = _write_config(tmp_path, "jev:\n  enabled: true\n")
    before = config.read_text(encoding="utf-8")

    result = runner.invoke(app, ["jev", "set", key, value, "--cwd", str(tmp_path)])

    assert result.exit_code != 0
    assert config.read_text(encoding="utf-8") == before


def test_status_lists_model_thresholds_as_uncalibrated(tmp_path: Path) -> None:
    _write_config(
        tmp_path,
        "jev:\n"
        "  thresholdsByModel:\n"
        "    jev-1.13.0:\n"
        "      unit/v1.certain: 0.95\n"
        "    decider-flash-2.1:\n"
        "      unit/v1.certain: 0.8\n",
    )

    result = runner.invoke(app, ["jev", "status", "--cwd", str(tmp_path)], env=_DUMB_ENV)

    assert result.exit_code == 0, result.output
    # The console wraps long lines, so compare on re-joined text.
    flat = " ".join(result.output.split())
    lines = {
        entry.split(" ", 1)[0]: entry
        for entry in flat.replace("thresholdsByModel.", "\nthresholdsByModel.").splitlines()
        if entry.startswith("thresholdsByModel.")
    }
    running = lines["thresholdsByModel.jev-1.13.0"]
    other = lines["thresholdsByModel.decider-flash-2.1"]
    assert "unit/v1.certain=0.95" in running
    assert "replaces the shared values" in running
    assert "unit/v1.certain=0.8" in other
    assert "not the running model" in other
    assert "uncalibrated" in running
    assert "uncalibrated" in other
    assert "thresholds: " in result.output


def test_status_prints_no_model_threshold_line_by_default(tmp_path: Path) -> None:
    _write_config(tmp_path, "jev:\n  enabled: true\n")

    result = runner.invoke(app, ["jev", "status", "--cwd", str(tmp_path)], env=_DUMB_ENV)

    assert result.exit_code == 0, result.output
    assert "thresholdsByModel" not in result.output


def test_status_reports_effective_values_and_advisory_note(tmp_path: Path) -> None:
    _write_config(tmp_path, "jev:\n  enabled: true\n")

    result = runner.invoke(app, ["jev", "status", "--cwd", str(tmp_path)])

    assert result.exit_code == 0, result.output
    assert "enabled: True" in result.output
    assert "advisory" in result.output.lower()
    assert "never skips the reviewer" in result.output.lower()


def test_patch_jev_enabled_yaml_preserves_comments() -> None:
    original = "# dogfood — do not strip\nother:\n  x: 1\njev:\n  enabled: false  # note\n"
    updated = patch_jev_enabled_yaml(original, enabled=True)
    assert "# dogfood — do not strip" in updated
    assert "other:\n  x: 1" in updated
    assert "enabled: true" in updated


def test_gh_apply_opens_default_branch_pr_for_enable() -> None:
    current = "jev:\n  enabled: false\n"
    encoded = base64.b64encode(current.encode("utf-8")).decode("ascii")
    calls: list[list[str]] = []
    put_payloads: list[str | None] = []

    def _gh(args: list[str], *, input_text: str | None = None) -> str:
        calls.append(args)
        if args[:2] == ["repo", "view"]:
            return json.dumps({"nameWithOwner": "acme/demo", "defaultBranchRef": {"name": "main"}})
        if args[:2] == ["api", "repos/acme/demo/contents/.mergecraft/config.yaml?ref=main"]:
            return json.dumps({"content": encoded, "sha": "blobsha"})
        if args[:2] == ["api", "repos/acme/demo/git/ref/heads/mergecraft/jev-enable"]:
            return json.dumps({"message": "Not Found"})
        if args[:2] == ["api", "repos/acme/demo/git/ref/heads/main"]:
            return json.dumps({"object": {"sha": "a" * 40}})
        if args[:3] == ["api", "-X", "POST"]:
            return json.dumps({"ref": "refs/heads/mergecraft/jev-enable"})
        if args[:3] == ["api", "-X", "PUT"]:
            put_payloads.append(input_text)
            return json.dumps({"content": {"sha": "new"}})
        if args[:2] == ["pr", "list"]:
            return "[]"
        if args[:2] == ["pr", "create"]:
            return "https://github.com/acme/demo/pull/786\n"
        raise AssertionError(args)

    url = apply_jev_enabled_on_default_branch(enabled=True, runner=_gh)

    assert url == "https://github.com/acme/demo/pull/786"
    assert len(put_payloads) == 1
    assert put_payloads[0] is not None
    body = json.loads(put_payloads[0])
    assert body["branch"] == "mergecraft/jev-enable"
    decoded = base64.b64decode(body["content"]).decode("utf-8")
    assert "enabled: true" in decoded
    pr_create_calls = [call for call in calls if call[:2] == ["pr", "create"]]
    assert len(pr_create_calls) == 1
    assert "${{" not in (pr_create_calls[0][-1] or "")


# --- MC-24045d: a commented config must never gain a second ``jev:`` key -------
#
# `append_config_mapping` appends a new top-level mapping. PyYAML keeps the
# last duplicate key, so appending silently discarded every Jev setting the
# consumer already had. These pin the in-place behaviour for both write paths.


_COMMENTED_CONFIG = """# repo config with a comment
model: sonnet

jev:
  # why this budget
  budgetTokens: 123456
  enabled: false

# trailing comment belongs to tracing
tracing:
  enabled: true
"""


def _write_commented_config(tmp_path: Path) -> Path:
    config = tmp_path / ".mergecraft" / "config.yaml"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(_COMMENTED_CONFIG, encoding="utf-8")
    return config


def test_enable_on_commented_config_keeps_existing_jev_keys(tmp_path: Path) -> None:
    """A commented config with existing Jev keys must not lose them on enable."""
    config = _write_commented_config(tmp_path)

    result = runner.invoke(app, ["jev", "enable", "--cwd", str(tmp_path)])

    assert result.exit_code == 0, result.stdout
    raw = config.read_text(encoding="utf-8")
    assert raw.count("\njev:") + raw.startswith("jev:") == 1, f"duplicate jev key:\n{raw}"
    loaded = yaml.safe_load(raw)
    assert loaded["jev"]["enabled"] is True
    assert loaded["jev"]["budgetTokens"] == 123456, "existing Jev settings were discarded"
    assert loaded["model"] == "sonnet"
    assert loaded["tracing"] == {"enabled": True}


def test_enable_on_commented_config_preserves_comments(tmp_path: Path) -> None:
    """The in-block and trailing comments survive an enable."""
    config = _write_commented_config(tmp_path)

    runner.invoke(app, ["jev", "enable", "--cwd", str(tmp_path)])

    raw = config.read_text(encoding="utf-8")
    assert "# repo config with a comment" in raw
    assert "# why this budget" in raw
    assert "# trailing comment belongs to tracing" in raw


def test_set_on_commented_config_keeps_existing_jev_keys(tmp_path: Path) -> None:
    """``set`` rewrites the block in place rather than appending a second one."""
    config = _write_commented_config(tmp_path)

    result = runner.invoke(app, ["jev", "set", "budgetTokens", "999", "--cwd", str(tmp_path)])

    assert result.exit_code == 0, result.stdout
    raw = config.read_text(encoding="utf-8")
    assert raw.count("\njev:") + raw.startswith("jev:") == 1, f"duplicate jev key:\n{raw}"
    loaded = yaml.safe_load(raw)
    assert loaded["jev"]["budgetTokens"] == 999
    assert loaded["jev"]["enabled"] is False, "the untouched key was discarded"
    assert loaded["model"] == "sonnet"
    assert loaded["tracing"] == {"enabled": True}
    assert "# trailing comment belongs to tracing" in raw


def test_repeated_writes_never_accumulate_jev_keys(tmp_path: Path) -> None:
    """Enable, disable and set in sequence leave exactly one ``jev:`` mapping."""
    config = _write_commented_config(tmp_path)

    runner.invoke(app, ["jev", "enable", "--cwd", str(tmp_path)])
    runner.invoke(app, ["jev", "disable", "--cwd", str(tmp_path)])
    runner.invoke(app, ["jev", "set", "budgetTokens", "777", "--cwd", str(tmp_path)])
    runner.invoke(app, ["jev", "enable", "--cwd", str(tmp_path)])

    raw = config.read_text(encoding="utf-8")
    assert raw.count("\njev:") + raw.startswith("jev:") == 1, f"duplicate jev key:\n{raw}"
    loaded = yaml.safe_load(raw)
    assert loaded["jev"] == {"budgetTokens": 777, "enabled": True}


# --- MC-3b1980: every YAML boolean spelling must be replaced, not duplicated --
#
# patch_jev_enabled_yaml matched only unquoted lowercase true/false. A valid
# `enabled: True` fell through to the insert path, which added a second
# `enabled` key ahead of the original — and PyYAML keeps the last one, so
# `jev disable` printed success while Jev stayed enabled.


@pytest.mark.parametrize(
    "spelling",
    ["true", "True", "TRUE", "yes", "Yes", "on", '"true"', "'true'"],
)
def test_disable_turns_off_every_truthy_yaml_spelling(tmp_path: Path, spelling: str) -> None:
    """``disable`` must actually disable, whatever spelling the consumer used."""
    config = tmp_path / ".mergecraft" / "config.yaml"
    config.parent.mkdir(parents=True)
    config.write_text(f"# note\njev:\n  enabled: {spelling}\n", encoding="utf-8")

    result = runner.invoke(app, ["jev", "disable", "--cwd", str(tmp_path)])

    assert result.exit_code == 0, result.stdout
    raw = config.read_text(encoding="utf-8")
    assert raw.count("enabled:") == 1, f"duplicate enabled key for {spelling!r}:\n{raw}"
    loaded = yaml.safe_load(raw)
    assert loaded["jev"]["enabled"] is False, (
        f"disable reported success but {spelling!r} survived as {loaded['jev']['enabled']!r}"
    )


@pytest.mark.parametrize("spelling", ["false", "False", "FALSE", "no", "off", '"false"'])
def test_enable_turns_on_every_falsey_yaml_spelling(tmp_path: Path, spelling: str) -> None:
    """``enable`` is the mirror case and must not leave the old value last."""
    config = tmp_path / ".mergecraft" / "config.yaml"
    config.parent.mkdir(parents=True)
    config.write_text(f"# note\njev:\n  enabled: {spelling}\n", encoding="utf-8")

    result = runner.invoke(app, ["jev", "enable", "--cwd", str(tmp_path)])

    assert result.exit_code == 0, result.stdout
    raw = config.read_text(encoding="utf-8")
    assert raw.count("enabled:") == 1, f"duplicate enabled key for {spelling!r}:\n{raw}"
    assert yaml.safe_load(raw)["jev"]["enabled"] is True


def test_toggle_preserves_an_inline_comment_on_the_enabled_line(tmp_path: Path) -> None:
    """A trailing comment on the toggled line survives the rewrite."""
    config = tmp_path / ".mergecraft" / "config.yaml"
    config.parent.mkdir(parents=True)
    config.write_text("# note\njev:\n  enabled: True  # why\n", encoding="utf-8")

    runner.invoke(app, ["jev", "disable", "--cwd", str(tmp_path)])

    raw = config.read_text(encoding="utf-8")
    assert "# why" in raw
    assert yaml.safe_load(raw)["jev"]["enabled"] is False


def test_write_is_verified_and_falls_back_when_the_line_patch_misses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A patcher that silently no-ops must not be reported as success."""
    config = tmp_path / ".mergecraft" / "config.yaml"
    config.parent.mkdir(parents=True)
    config.write_text("# note\njev:\n  enabled: true\n", encoding="utf-8")

    monkeypatch.setattr(jev_cmd, "patch_jev_enabled_yaml", lambda text, *, enabled: text)

    result = runner.invoke(app, ["jev", "disable", "--cwd", str(tmp_path)])

    assert result.exit_code == 0, result.stdout
    assert yaml.safe_load(config.read_text(encoding="utf-8"))["jev"]["enabled"] is False, (
        "the post-write check did not catch a no-op patcher"
    )


# --- #803: group/command help lists every command and option -----------------


def test_group_help_documents_each_command_and_all_options() -> None:
    """``mergecraft jev --help`` is the operator-facing catalog (#803)."""
    result = runner.invoke(app, ["jev", "--help"], env=_DUMB_ENV)
    assert result.exit_code == 0, result.output
    out = result.output.lower()
    for needle in (
        "enable",
        "disable",
        "status",
        "set",
        "--cwd",
        "--github",
        "typesafe_api_key",
        "budgettokens",
        "packs.",
        "thresholds.",
        "advisory",
    ):
        assert needle in out, f"missing {needle!r} in jev --help:\n{result.output}"


@pytest.mark.parametrize(
    ("args", "needles"),
    [
        (
            ["jev", "enable", "--help"],
            ("--cwd", "--github", "typesafe_api_key", ".env", "secret"),
        ),
        (
            ["jev", "disable", "--help"],
            ("--cwd", "--github", "does not delete"),
        ),
        (
            ["jev", "status", "--help"],
            ("--cwd", "--github", "typesafe_api_key", "advisory"),
        ),
        (
            ["jev", "set", "--help"],
            ("--cwd", "budgettokens", "packs.", "thresholds.", "jevsettings"),
        ),
    ],
)
def test_subcommand_help_documents_its_options(args: list[str], needles: tuple[str, ...]) -> None:
    result = runner.invoke(app, args, env=_DUMB_ENV)
    assert result.exit_code == 0, result.output
    out = result.output.lower()
    assert needles
    for needle in needles:
        assert needle in out, f"missing {needle!r} in {' '.join(args)}:\n{result.output}"


# --- #803: enable collects and persists TYPESAFE_API_KEY ---------------------


def test_enable_prompts_and_saves_key_when_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Interactive enable with no key writes the prompt value to .env."""
    _write_config(tmp_path, "models:\n  - anthropic/claude-sonnet\n")
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    monkeypatch.delenv("MERGECRAFT_ENV", raising=False)
    monkeypatch.setenv("MERGECRAFT_FORCE_INTERACTIVE", "1")
    monkeypatch.setattr(jev_cmd.getpass, "getpass", lambda _prompt="": "ts-test-key")

    result = runner.invoke(app, ["jev", "enable", "--cwd", str(tmp_path)])

    assert result.exit_code == 0, result.output
    env_path = tmp_path / ".env"
    assert env_path.is_file()
    assert dotenv_values(env_path)["TYPESAFE_API_KEY"] == "ts-test-key"
    assert "saved" in result.output.lower()
    assert "ts-test-key" not in result.output


def test_enable_does_not_prompt_when_key_already_in_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_config(tmp_path, "jev:\n  enabled: false\n")
    monkeypatch.setenv("TYPESAFE_API_KEY", "already-there")
    monkeypatch.delenv("MERGECRAFT_ENV", raising=False)
    monkeypatch.setenv("MERGECRAFT_FORCE_INTERACTIVE", "1")
    prompted: list[str] = []
    monkeypatch.setattr(
        jev_cmd.getpass, "getpass", lambda prompt="": prompted.append(prompt) or "new-key"
    )

    result = runner.invoke(app, ["jev", "enable", "--cwd", str(tmp_path)])

    assert result.exit_code == 0, result.output
    assert prompted == []
    assert not (tmp_path / ".env").exists()


def test_enable_does_not_prompt_when_key_already_in_dotenv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_config(tmp_path, "jev:\n  enabled: false\n")
    (tmp_path / ".env").write_text("TYPESAFE_API_KEY=from-file\n", encoding="utf-8")
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    monkeypatch.delenv("MERGECRAFT_ENV", raising=False)
    monkeypatch.setenv("MERGECRAFT_FORCE_INTERACTIVE", "1")
    prompted: list[str] = []
    monkeypatch.setattr(
        jev_cmd.getpass, "getpass", lambda prompt="": prompted.append(prompt) or "new-key"
    )

    result = runner.invoke(app, ["jev", "enable", "--cwd", str(tmp_path)])

    assert result.exit_code == 0, result.output
    assert prompted == []
    assert dotenv_values(tmp_path / ".env")["TYPESAFE_API_KEY"] == "from-file"


def test_enable_skips_prompt_when_not_interactive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_config(tmp_path, "jev:\n  enabled: false\n")
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    monkeypatch.delenv("MERGECRAFT_ENV", raising=False)
    monkeypatch.delenv("MERGECRAFT_FORCE_INTERACTIVE", raising=False)
    monkeypatch.setenv("MERGECRAFT_NONINTERACTIVE", "1")
    monkeypatch.setattr(
        jev_cmd.getpass,
        "getpass",
        lambda _prompt="": (_ for _ in ()).throw(AssertionError("getpass must not run")),
    )

    result = runner.invoke(app, ["jev", "enable", "--cwd", str(tmp_path)])

    assert result.exit_code == 0, result.output
    assert not (tmp_path / ".env").exists()
    assert "credential_absent" in result.output


def test_enable_github_sets_secret_when_key_available_and_secret_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_config(tmp_path, "jev:\n  enabled: false\n")
    monkeypatch.setenv("TYPESAFE_API_KEY", "ts-from-env")
    monkeypatch.setattr(
        jev_cmd, "apply_jev_enabled_on_default_branch", lambda **_kw: "https://example/pr/1"
    )
    monkeypatch.setattr(jev_cmd, "_current_repo_slug", lambda: "acme/demo")
    monkeypatch.setattr(jev_cmd, "_github_secret_present", lambda **_kw: False)
    captured: list[dict[str, str]] = []

    def _recorder(*, name: str, value: str, repo_slug: str) -> bool:
        captured.append({"name": name, "value": value, "repo_slug": repo_slug})
        return True

    monkeypatch.setattr(jev_cmd, name(jev_cmd, "set_gh_secret"), _recorder)

    result = runner.invoke(app, ["jev", "enable", "--cwd", str(tmp_path), "--github"])

    assert result.exit_code == 0, result.output
    assert captured == [
        {"name": "TYPESAFE_API_KEY", "value": "ts-from-env", "repo_slug": "acme/demo"}
    ]
    assert "Actions secret" in result.output or "actions secret" in result.output.lower()
    assert "ts-from-env" not in result.output


def test_enable_github_leaves_existing_secret(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_config(tmp_path, "jev:\n  enabled: false\n")
    monkeypatch.setenv("TYPESAFE_API_KEY", "ts-from-env")
    monkeypatch.setattr(
        jev_cmd, "apply_jev_enabled_on_default_branch", lambda **_kw: "https://example/pr/1"
    )
    monkeypatch.setattr(jev_cmd, "_current_repo_slug", lambda: "acme/demo")
    monkeypatch.setattr(jev_cmd, "_github_secret_present", lambda **_kw: True)
    monkeypatch.setattr(
        jev_cmd,
        name(jev_cmd, "set_gh_secret"),
        lambda **_kw: (_ for _ in ()).throw(AssertionError("must not overwrite a present secret")),
    )

    result = runner.invoke(app, ["jev", "enable", "--cwd", str(tmp_path), "--github"])

    assert result.exit_code == 0, result.output
    assert "already present" in result.output


def test_enable_github_does_not_write_when_secret_lookup_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed ``gh secret list`` must not be treated as absent (#804 review)."""
    _write_config(tmp_path, "jev:\n  enabled: false\n")
    monkeypatch.setenv("TYPESAFE_API_KEY", "ts-from-env")
    monkeypatch.setattr(
        jev_cmd, "apply_jev_enabled_on_default_branch", lambda **_kw: "https://example/pr/1"
    )
    monkeypatch.setattr(jev_cmd, "_current_repo_slug", lambda: "acme/demo")
    monkeypatch.setattr(jev_cmd, "_github_secret_present", lambda **_kw: None)
    monkeypatch.setattr(
        jev_cmd,
        name(jev_cmd, "set_gh_secret"),
        lambda **_kw: (_ for _ in ()).throw(
            AssertionError("must not write when secret presence is unknown")
        ),
    )

    result = runner.invoke(app, ["jev", "enable", "--cwd", str(tmp_path), "--github"])

    assert result.exit_code == 0, result.output
    assert "unknown" in result.output.lower()
    assert "lookup failed" in result.output.lower()
    assert "ts-from-env" not in result.output


def test_enable_github_prints_set_command_when_key_and_secret_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_config(tmp_path, "jev:\n  enabled: false\n")
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    monkeypatch.delenv("MERGECRAFT_ENV", raising=False)
    monkeypatch.delenv("MERGECRAFT_FORCE_INTERACTIVE", raising=False)
    monkeypatch.setenv("MERGECRAFT_NONINTERACTIVE", "1")
    monkeypatch.setattr(
        jev_cmd, "apply_jev_enabled_on_default_branch", lambda **_kw: "https://example/pr/1"
    )
    monkeypatch.setattr(jev_cmd, "_current_repo_slug", lambda: "acme/demo")
    monkeypatch.setattr(jev_cmd, "_github_secret_present", lambda **_kw: False)
    monkeypatch.setattr(
        jev_cmd,
        name(jev_cmd, "set_gh_secret"),
        lambda **_kw: (_ for _ in ()).throw(AssertionError("no key to store")),
    )

    result = runner.invoke(app, ["jev", "enable", "--cwd", str(tmp_path), "--github"])

    assert result.exit_code == 0, result.output
    assert "gh secret set TYPESAFE_API_KEY --repo acme/demo" in result.output
