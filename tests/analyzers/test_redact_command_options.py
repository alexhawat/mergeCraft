"""Command-aware credential options and URL userinfo are redacted.

§Y7 forms that leaked are RED until the command-aware patterns land; the
ordinary option forms in D6 stay readable, through a log line and a published
comment (K-SAFE 1). Values are obviously fake placeholders.
"""

from __future__ import annotations

import pytest

from mergecraft.analyzers.redact import redact_log_message, redact_secrets
from mergecraft.redaction_sentinel import REDACTION_SENTINEL

_PW = "canarypw1"
_URL = "https://example.test"
_BASIC = "dXNlcjpwYXNz"


def _assert_redacted_everywhere(text: str, secret: str) -> None:
    rendered = (
        redact_secrets(text),
        redact_log_message(f"log line: {text}"),
        redact_secrets(f"comment: {text}"),
    )
    assert all(secret not in out for out in rendered), (
        f"{secret!r} leaked through {text!r}: {rendered!r}"
    )
    assert all(REDACTION_SENTINEL in out for out in rendered), (
        f"no redaction sentinel in {rendered!r}"
    )


def _assert_readable_everywhere(text: str) -> None:
    assert redact_secrets(text) == text
    assert redact_log_message(f"log line: {text}") == f"log line: {text}"
    assert redact_secrets(f"comment: {text}") == f"comment: {text}"


@pytest.mark.xfail(reason="green after W3: command-aware redaction patterns", strict=True)
@pytest.mark.parametrize(
    ("text", "secret"),
    [
        (f"curl -su alice:{_PW} {_URL}", _PW),
        (f"curl -sSu alice:{_PW} {_URL}", _PW),
        (f"curl -sSLu alice:{_PW} {_URL}", _PW),
        (f"curl -sSLU alice:{_PW} {_URL}", _PW),
        (f"curl -sSualice:{_PW} {_URL}", _PW),
        (f"curl -U alice:{_PW} {_URL}", _PW),
        (f"curl -Ualice:{_PW} {_URL}", _PW),
        (f"mysql -p{_PW} -h db.example.test", _PW),
        (f"mysqldump -p{_PW} db.example.test", _PW),
        (f"mariadb -p{_PW} -h db.example.test", _PW),
        (f"docker login -p{_PW} registry.example.test", _PW),
        (f"docker login -p {_PW} registry.example.test", _PW),
        (f"podman login -p{_PW} registry.example.test", _PW),
        (f"podman login -p {_PW} registry.example.test", _PW),
        (f"helm registry login -p{_PW} registry.example.test", _PW),
        (f"helm registry login -p {_PW} registry.example.test", _PW),
        (f"az login -p{_PW}", _PW),
        (f"az login -p {_PW}", _PW),
        (f"sshpass -p{_PW} ssh user@host.example.test", _PW),
        (f"sshpass -p {_PW} ssh user@host.example.test", _PW),
        (f"redis-cli -a {_PW}", _PW),
        (f"redis-cli -a{_PW}", _PW),
        (f"mongosh -p{_PW} mongodb://db.example.test", _PW),
        (f"mongosh -p {_PW} mongodb://db.example.test", _PW),
        (f"smbclient -U user%{_PW} //server/share", _PW),
        (f"smbclient -U 'user%{_PW}' //server/share", _PW),
        ("https://plainvalue@example.test/path", "plainvalue"),
        (f"Authorization: Basic {_BASIC}", _BASIC),
        (f"echo {_PW} | docker login --password-stdin registry.example.test", _PW),
    ],
    ids=[
        "curl-su",
        "curl-sSu",
        "curl-sSLu",
        "curl-sSLU",
        "curl-bundled-glued",
        "curl-U-space",
        "curl-U-glued",
        "mysql-p-glued",
        "mysqldump-p-glued",
        "mariadb-p-glued",
        "docker-login-p-glued",
        "docker-login-p-space",
        "podman-login-p-glued",
        "podman-login-p-space",
        "helm-registry-login-p-glued",
        "helm-registry-login-p-space",
        "az-login-p-glued",
        "az-login-p-space",
        "sshpass-p-glued",
        "sshpass-p-space",
        "redis-cli-a-space",
        "redis-cli-a-glued",
        "mongosh-p-glued",
        "mongosh-p-space",
        "smbclient-U-bare",
        "smbclient-U-quoted",
        "url-sole-userinfo",
        "authorization-basic-short",
        "echo-piped-login",
    ],
)
def test_command_password_forms_are_redacted(text: str, secret: str) -> None:
    _assert_redacted_everywhere(text, secret)


@pytest.mark.xfail(reason="green after W3: x-access-token is a readable URL user name", strict=True)
def test_url_user_exception_x_access_token_stays_readable() -> None:
    text = "https://x-access-token@github.com/org/repo.git"

    _assert_readable_everywhere(text)


@pytest.mark.parametrize(
    "text",
    [
        "mkdir -p src",
        "docker run -p 80:80 nginx",
        "cp -p a b",
        "ssh -p 22 host.example.test",
        "git@github.com:org/repo.git",
        "git@host",
        "mysql -p",
        "https://git@github.com/org/repo.git",
    ],
    ids=[
        "mkdir-p",
        "docker-run-p",
        "cp-p",
        "ssh-p",
        "scp-remote",
        "git-at-host",
        "mysql-p-no-value",
        "url-git-user",
    ],
)
def test_ordinary_options_and_git_hosts_stay_readable(text: str) -> None:
    _assert_readable_everywhere(text)
