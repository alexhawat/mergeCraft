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
@pytest.mark.xfail(reason="green after W4", strict=True)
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
        "skopeo copy --src-creds",
        "flux --creds",
        *_COMMANDS,
    ],
)
@pytest.mark.xfail(reason="green after W4", strict=True)
def test_literal_argv(prefix: str) -> None:
    argv = prefix.split() + ["canary"]
    assert redact_secrets(json.dumps(argv)) == json.dumps([*argv[:-1], "<redacted>"])


@pytest.mark.parametrize("join", ["=", " "])
@pytest.mark.xfail(reason="green after W4", strict=True)
def test_literal_long_option(join: str) -> None:
    assert [
        key for key in _LONG if "canary" in redact_secrets(f"unlisted --{key}{join}canary")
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


@pytest.mark.xfail(reason="green after W4", strict=True)
def test_compact_argv() -> None:
    argv = '["docker","run","-p","8080:80"]'
    assert redact_secrets(argv) == argv
