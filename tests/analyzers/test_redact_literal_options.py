"""Argument values are masked according to their command and option."""

import json

import pytest

from mergecraft.analyzers.redact import redact_secrets

_COMMANDS = (
    "mycli -p",
    "sqlcmd -P",
    "cqlsh -p",
    "influx -password",
    "cosign login -p",
    "twine upload -p",
    "cf login -p",
    "ldapsearch -w",
    "openssl enc -k",
    "openssl enc -pass",
    "7z -p",
    "zip -P",
    "unzip -P",
    "keytool -storepass",
    "keytool -keypass",
    "rabbitmqadmin -p",
)
_LONG = (
    "token",
    "secret",
    "client-token",
    "passwd",
    "passphrase",
    "apikey",
    "api-key",
    "creds",
    "credentials",
    "storepass",
    "keypass",
    "proxy-password",
    "private-secret",
)


@pytest.mark.parametrize("join", ["", " "])
def test_literal_short_option(join: str) -> None:
    assert [
        prefix for prefix in _COMMANDS if "canary" in redact_secrets(prefix + join + "canary")
    ] == []


@pytest.mark.parametrize(
    "prefix",
    [
        *(f"tool --{key}" for key in _LONG),
        "vault login",
        "htpasswd -b file user",
        "htpasswd -b -C 10 file user",
        "vault login -method token",
        "skopeo copy --src-creds",
        "flux --creds",
        *_COMMANDS,
    ],
)
def test_literal_argv(prefix: str) -> None:
    argv = [*prefix.split(), "canary"]
    assert redact_secrets(json.dumps(argv)) == json.dumps([*argv[:-1], "<redacted>"])


@pytest.mark.parametrize("join", ["=", " "])
def test_literal_long_option(join: str) -> None:
    options = (
        *_LONG,
        "api_key",
        "private-passphrase",
        "USER-TOKEN",
        "client-credentials",
        "account-KEYPASS",
        "session-storepass",
    )
    assert [
        key for key in options if "canary" in redact_secrets(f"unlisted --{key}{join}canary")
    ] == []


@pytest.mark.parametrize(
    "command",
    [
        "pgcli -W database",
        "snowsql -p 443",
        "impala-shell -p 80",
        "docker run -p 8080:80",
        "ssh -p 22 host",
        "psql -p 5432",
    ],
)
def test_prompt_and_ports(command: str) -> None:
    assert redact_secrets(command) == command


def test_compact_argv() -> None:
    argv = '["docker","run","-p","8080:80"]'
    assert redact_secrets(argv) == argv


@pytest.mark.parametrize(
    "prefix",
    [
        *_COMMANDS,
        "vault login",
        "htpasswd -nb user",
        "htpasswd -cb file user",
        *(f"tool --{key}" for key in _LONG),
    ],
)
def test_nested_argv_masks_only_sensitive_items(prefix: str) -> None:
    from mergecraft.analyzers.redact import redact_analyzer_output

    payload = {"argv": [*prefix.split(), 'canary" with space', "other"]}
    result = json.loads(redact_analyzer_output(json.dumps(payload), tool_id="demo"))
    assert result == {"argv": [*prefix.split(), "<redacted>", "other"]}


@pytest.mark.parametrize(
    "prefix",
    [
        "vault login",
        "htpasswd -b file user",
        "htpasswd -b -C 10 file user",
        "vault login -method token",
        "htpasswd -nb user",
        "htpasswd -cb file user",
        "openssl enc -passin",
        "openssl enc -passout",
        "7za -p",
        "7zz -p",
        "flux --creds",
        "skopeo copy --src-creds",
    ],
)
def test_positional_and_user_password(prefix: str) -> None:
    assert redact_secrets(f"{prefix} user:canary") == f"{prefix} <redacted>"


def test_embedded_list_preserves_argument_boundaries() -> None:
    args = ["tool", "--token", 'foo"canary', "other"]
    expected = ["tool", "--token", "<redacted>", "other"]
    assert redact_secrets(f"run {json.dumps(args)}") == f"run {json.dumps(expected)}"


@pytest.mark.parametrize(
    "message",
    [
        'failed ["--token=canary"]',
        'failed ["tool", "--token=canary"].',
        '{"argv":["tool", "--token=canary"]}',
        '["--token=canary", 1]',
        '[1, "--passphrase=canary"]',
        'subprocess.run(["docker", "login", "--token=canary"])',
        "command = ['--token=canary', None]",
    ],
)
def test_embedded_option_preserves_list_syntax(message: str) -> None:
    assert redact_secrets(message) == message.replace("canary", "<redacted>")


@pytest.mark.parametrize("client", ["podman-remote", "oc"])
def test_login_stdin_keeps_registry(client: str) -> None:
    message = f"{client} login --password-stdin registry"
    assert redact_secrets(message) == message


def test_quoted_value_ending_in_comma_is_still_secret() -> None:
    assert redact_secrets('tool "--token=canary,"') == 'tool "--token=<redacted>"'
