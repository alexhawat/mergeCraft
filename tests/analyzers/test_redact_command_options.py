"""Command-aware credential options and URL userinfo are redacted.

Each form is redacted through a log line and a published comment; ordinary
option forms stay readable. Values are obviously fake placeholders.
"""

from __future__ import annotations

import time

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
        (f'{{"Authorization": "Basic {_BASIC}"}}', _BASIC),
        (f"echo {_PW} | docker login --password-stdin registry.example.test", _PW),
        (f"curl -s -H 'Accept: application/json' -sSLu alice:{_PW} {_URL}", _PW),
        (f"curl -s -H 'Accept: x' -sSualice:{_PW} {_URL}", _PW),
        (f"curl -sS -U alice:{_PW} {_URL}", _PW),
        (f"docker login -u ci -p{_PW} registry.example.test", _PW),
        (f"docker login --username ci -p {_PW} registry.example.test", _PW),
        (f"mysql -h db.example.test -u app -p{_PW}", _PW),
        (f"mysqldump -h db.example.test -p{_PW} db", _PW),
        (f"smbclient //server/share -U 'user%{_PW}'", _PW),
        (f"redis-cli -h db.example.test -a {_PW}", _PW),
        (f"mongosh --host db.example.test -p{_PW}", _PW),
        (f"sshpass -f file -p {_PW} ssh user@host.example.test", _PW),
        (f"echo -n {_PW} | docker login --password-stdin registry.example.test", _PW),
        (f"printf '%s' {_PW} | docker login --password-stdin registry.example.test", _PW),
        (f"docker login --password-stdin registry.example.test <<< {_PW}", _PW),
        (f"echo {_PW}|docker login --password-stdin registry.example.test", _PW),
        (f"printf {_PW} | docker login --password-stdin registry.example.test", _PW),
        (f"printf '%s' {_PW}|docker login --password-stdin registry.example.test", _PW),
        (f"docker login <<<{_PW} --password-stdin registry.example.test", _PW),
        (f"/usr/bin/mysql -p{_PW} db", _PW),
        (f"/usr/bin/curl -su alice:{_PW} {_URL}", _PW),
        (f"./docker login -p{_PW} registry.example.test", _PW),
        (f"docker --config /x login -p{_PW} registry.example.test", _PW),
        (f"echo {_PW} | docker --config /x login --password-stdin registry.example.test", _PW),
        (f"echo {_PW} |& docker login --password-stdin registry.example.test", _PW),
        (f'docker login "-p{_PW}" registry.example.test', _PW),
        (f'Authorization: Basic "{_BASIC}"', _BASIC),
        (f"Authorization: Basic '{_BASIC}'", _BASIC),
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
        "authorization-basic-json",
        "echo-piped-login",
        "curl-flags-before-bundle-separate",
        "curl-flags-before-bundle-glued",
        "curl-flags-before-U",
        "docker-login-flags-before",
        "docker-login-flag-before-space",
        "mysql-flags-before",
        "mysqldump-flags-before",
        "smbclient-arg-before-U",
        "redis-cli-flag-before",
        "mongosh-flag-before",
        "sshpass-flag-before",
        "echo-n-piped-login",
        "printf-piped-login",
        "herestring-login",
        "echo-piped-login-glued-pipe",
        "printf-single-arg-piped-login",
        "printf-glued-pipe",
        "herestring-before-stdin-flag",
        "mysql-path-qualified",
        "curl-path-qualified",
        "docker-path-qualified",
        "docker-global-flag-before-login",
        "docker-global-flag-piped-login",
        "echo-pipe-stderr-login",
        "quoted-option-token",
        "authorization-basic-double-quoted",
        "authorization-basic-single-quoted",
    ],
)
def test_command_password_forms_are_redacted(text: str, secret: str) -> None:
    _assert_redacted_everywhere(text, secret)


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


def test_repeated_command_words_redact_linearly() -> None:
    command_line = "docker login " * 8000
    here_string_line = "docker login --password-stdin " + "<<< " * 4000 + "pw"
    kept_url_line = "https://x-access-token@github.com/org/repo " * 3000

    started = time.monotonic()
    command_out = redact_secrets(command_line)
    here_string_out = redact_secrets(here_string_line)
    url_out = redact_secrets(kept_url_line)
    elapsed = time.monotonic() - started

    assert command_out == command_line
    assert "pw" not in here_string_out
    assert url_out == kept_url_line
    assert elapsed < 5.0


def test_high_entropy_path_after_kept_url_user_is_redacted() -> None:
    segment = "AbCdEfGhIjKlMnOpQrStUvWxYz012345"

    out = redact_secrets(f"https://git@github.com/org/{segment}.git")

    assert segment not in out
    assert out.startswith("https://git@")


def test_continued_command_password() -> None:
    for continuation in ("\\\n", "\\\r\n"):
        text = "mysql -p" + continuation + _PW + "\nnext"
        _assert_redacted_everywhere(text, _PW)
        assert redact_secrets(text).count("\n") == 2
        _assert_redacted_everywhere("my" + continuation + "sql -p" + _PW, _PW)


def test_long_prefix_before_public_user() -> None:
    start = time.monotonic()
    assert "git@host" in redact_secrets("a" * 50000 + " https://git@host")
    assert time.monotonic() - start < 2


@pytest.mark.parametrize(
    "text",
    [
        f"'mysql' -p{_PW}",
        f'"/usr/bin/mysql" -p{_PW}',
        f"docker 'login' -p{_PW}",
        f"'echo' {_PW} | docker login '--password-stdin'",
        f'podman "login" "--password-stdin" <<< {_PW}',
        f"curl '-sualice:{_PW}' {_URL}",
        f'curl "-4sUalice:{_PW}" {_URL}',
        f"curl -4su alice:{_PW} {_URL}",
        f"curl '-6sU' alice:{_PW} {_URL}",
        f"my'sql' -p{_PW}",
        f"docker lo'gin' -p{_PW}",
        f"docker login --password-'stdin' <<< {_PW}",
    ],
)
def test_shell_quoting_and_numeric_bundles(text: str) -> None:
    _assert_redacted_everywhere(text, _PW)


@pytest.mark.parametrize("ending", ["\n", "\r\n"])
@pytest.mark.parametrize("count", [2, 4])
def test_escaped_backslash_ends_command(ending: str, count: int) -> None:
    prefix = "echo " + "\\" * count + ending
    command = prefix + "mysql -p" + _PW
    _assert_redacted_everywhere(command, _PW)
    assert redact_secrets(command).startswith(prefix)


@pytest.mark.parametrize(
    "text",
    [
        f"mysql '-p'{_PW}",
        f"mysql \\-p{_PW}",
        f"mysql -'p'{_PW}",
        f"mysql -\\p{_PW}",
        f"docker login '-'p {_PW}",
        f"curl '-sSu'alice:{_PW} {_URL}",
        f"curl -'4s'Ualice:{_PW} {_URL}",
        f"curl \\-sU alice:{_PW} {_URL}",
        f"curl -s\\ualice:{_PW} {_URL}",
    ],
)
def test_shell_flag_spelling(text: str) -> None:
    _assert_redacted_everywhere(text, _PW)


def test_mixed_quote_flags_keep_source_prefix_and_close_active_quote() -> None:
    prefix = "curl '-sSu'alice:'"
    assert redact_secrets(prefix + _PW + "'tail") == prefix + REDACTION_SENTINEL + "'"
