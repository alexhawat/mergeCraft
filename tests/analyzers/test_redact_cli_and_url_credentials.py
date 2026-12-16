"""CLI ``curl -u`` passwords and URL userinfo passwords are redacted.

The option, user name, scheme and host stay readable; only the password becomes
the redaction sentinel. Values with no password, scp-style git remotes, bare
user@host URLs and package ids are left untouched.
"""

from __future__ import annotations

import time
from typing import Final

import pytest

from mergecraft.analyzers.redact import redact_known_secret_patterns, redact_secrets
from mergecraft.redaction_sentinel import REDACTION_SENTINEL

_PW: Final[str] = "pw_redact_canary"
_PW2: Final[str] = "pw_second_canary"
_CURL: Final[str] = "curl"
_FLAG_U: Final[str] = "-u"
_USER: Final[str] = "alice"
_SCHEME: Final[str] = "postgres"
_CONTINUATION: Final[str] = "\\\n"


def _cli(option: str, credential: str, url: str = "https://api.example.test") -> str:
    return f"{_CURL} {option} {credential} {url}"


def _glued_cli(credential: str, url: str = "https://api.example.test") -> str:
    return f"{_CURL} {_FLAG_U}{credential} {url}"


def _flag_cli(flag_and_value: str, url: str = "https://api.example.test") -> str:
    return f"{_CURL} {flag_and_value} {url}"


def _credential(password: str) -> str:
    return f"{_USER}:{password}"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            _cli(_FLAG_U, _credential(_PW)),
            _cli(_FLAG_U, _credential(REDACTION_SENTINEL)),
        ),
        (
            _glued_cli(_credential(_PW)),
            _glued_cli(_credential(REDACTION_SENTINEL)),
        ),
        (
            _cli("--user", _credential(_PW)),
            _cli("--user", _credential(REDACTION_SENTINEL)),
        ),
        (
            _flag_cli("--user=" + _credential(_PW)),
            _flag_cli("--user=" + _credential(REDACTION_SENTINEL)),
        ),
        (
            _cli("--proxy-user", _credential(_PW)),
            _cli("--proxy-user", _credential(REDACTION_SENTINEL)),
        ),
        (
            " ".join(["wget", "--password=" + _PW, "https://example.test/file"]),
            " ".join(["wget", "--password=" + REDACTION_SENTINEL, "https://example.test/file"]),
        ),
        (
            " ".join(["curl", "--http-password=" + _PW, "https://example.test"]),
            " ".join(["curl", "--http-password=" + REDACTION_SENTINEL, "https://example.test"]),
        ),
        (
            " ".join(["curl", "--proxy-password=" + _PW, "https://example.test"]),
            " ".join(["curl", "--proxy-password=" + REDACTION_SENTINEL, "https://example.test"]),
        ),
    ],
    ids=[
        "curl-u",
        "curl-u-glued",
        "curl-user-space",
        "curl-user-equals",
        "curl-proxy-user",
        "wget-password",
        "http-password",
        "proxy-password",
    ],
)
def test_cli_password_option_redacts_only_the_password(text: str, expected: str) -> None:
    redacted = redact_secrets(text)

    assert _PW not in redacted
    assert redacted == expected


def test_curl_user_without_colon_is_unchanged() -> None:
    text = _cli(_FLAG_U, _USER)

    assert redact_secrets(text) == text


def test_every_credential_option_on_the_line_is_redacted() -> None:
    text = (
        f"{_CURL} {_FLAG_U} {_credential(_PW)} --proxy-user {_credential(_PW2)} "
        "https://api.example.test"
    )
    expected = (
        f"{_CURL} {_FLAG_U} {_credential(REDACTION_SENTINEL)} --proxy-user "
        f"{_credential(REDACTION_SENTINEL)} https://api.example.test"
    )

    assert redact_secrets(text) == expected


def test_a_quoted_password_with_a_space_is_redacted() -> None:
    text = _cli(_FLAG_U, f'"{_USER}:two words"')
    expected = _cli(_FLAG_U, f'"{_USER}:{REDACTION_SENTINEL}"')

    assert redact_secrets(text) == expected


@pytest.mark.parametrize("quote", ["'", '"'])
def test_a_password_quoted_after_the_user_is_redacted(quote: str) -> None:
    text = _cli(_FLAG_U, f"{_USER}:{quote}two words{quote}")
    expected = _cli(_FLAG_U, f"{_USER}:{quote}{REDACTION_SENTINEL}{quote}")

    assert redact_secrets(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "wget --password='two words' https://example.test/file",
            f"wget --password='{REDACTION_SENTINEL}' https://example.test/file",
        ),
        (
            'wget --password="two words" https://example.test/file',
            f'wget --password="{REDACTION_SENTINEL}" https://example.test/file',
        ),
        (
            "curl --http-password='two words' https://example.test",
            f"curl --http-password='{REDACTION_SENTINEL}' https://example.test",
        ),
        (
            "curl --proxy-password='two words' https://example.test",
            f"curl --proxy-password='{REDACTION_SENTINEL}' https://example.test",
        ),
        (
            "curl --password='two words' https://example.test",
            f"curl --password='{REDACTION_SENTINEL}' https://example.test",
        ),
    ],
    ids=["wget-single", "wget-double", "http-password", "proxy-password", "curl-password"],
)
def test_a_quoted_password_option_keeps_the_option_name(text: str, expected: str) -> None:
    redacted = redact_secrets(text)

    assert "two words" not in redacted
    assert redacted == expected


def test_a_user_like_url_path_is_not_a_credential_option() -> None:
    text = f"{_CURL} https://x.io/foo-user:latest"

    assert redact_secrets(text) == text


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            r"wget --password=pa\ ss\ cret https://example.test/file && echo ok",
            "wget --password=<redacted> https://example.test/file && echo ok".replace(
                "<redacted>", REDACTION_SENTINEL
            ),
        ),
        (
            r"wget --password pa\ ss https://example.test/file",
            f"wget --password {REDACTION_SENTINEL} https://example.test/file",
        ),
        (
            r"curl --http-password=pa\ ss\ cret https://example.test && echo ok",
            f"curl --http-password={REDACTION_SENTINEL} https://example.test && echo ok",
        ),
        (
            r"curl --proxy-password=pa\ ss https://example.test",
            f"curl --proxy-password={REDACTION_SENTINEL} https://example.test",
        ),
        (
            r"wget --password=pa\"ss https://example.test/file && echo ok",
            f"wget --password={REDACTION_SENTINEL} https://example.test/file && echo ok",
        ),
        (
            r"wget --password=pa\'ss https://example.test/file",
            f"wget --password={REDACTION_SENTINEL} https://example.test/file",
        ),
    ],
    ids=[
        "several-escaped-spaces",
        "space-separated-option",
        "http-password",
        "proxy-password",
        "escaped-double-quote",
        "escaped-single-quote",
    ],
)
def test_shell_escaped_flag_password_redacts_the_whole_word(text: str, expected: str) -> None:
    redacted = redact_secrets(text)

    assert redacted == expected


def test_a_trailing_backslash_in_a_flag_password_is_redacted() -> None:
    text = "wget --password=secret\\"

    expected = f"wget --password={REDACTION_SENTINEL}"

    assert redact_secrets(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            f"{_CURL} {_FLAG_U} {_USER}:pa\\ ss https://example.test && echo ok",
            f"{_CURL} {_FLAG_U} {_USER}:{REDACTION_SENTINEL} https://example.test && echo ok",
        ),
        (
            f"{_CURL} --user={_USER}:pa\\ ss\\ cret https://example.test",
            f"{_CURL} --user={_USER}:{REDACTION_SENTINEL} https://example.test",
        ),
        (
            f'{_CURL} {_FLAG_U} {_USER}:pa\\"ss https://example.test && echo ok',
            f"{_CURL} {_FLAG_U} {_USER}:{REDACTION_SENTINEL} https://example.test && echo ok",
        ),
    ],
    ids=["escaped-space", "user-equals-several-escaped-spaces", "escaped-quote"],
)
def test_shell_escaped_userinfo_password_redacts_the_whole_word(text: str, expected: str) -> None:
    redacted = redact_secrets(text)

    assert redacted == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            f"{_CURL} {_FLAG_U} {_USER}:'pa\"ss' https://example.test && echo ok",
            f"{_CURL} {_FLAG_U} {_USER}:'{REDACTION_SENTINEL}' https://example.test && echo ok",
        ),
        (
            f'{_CURL} {_FLAG_U} {_USER}:"pa\'ss" https://example.test && echo ok',
            f'{_CURL} {_FLAG_U} {_USER}:"{REDACTION_SENTINEL}" https://example.test && echo ok',
        ),
        (
            f"{_CURL} {_FLAG_U} 'alice:pa\"ss' https://example.test",
            f"{_CURL} {_FLAG_U} 'alice:{REDACTION_SENTINEL}' https://example.test",
        ),
        (
            f'{_CURL} {_FLAG_U} "alice:pa\'ss" https://example.test',
            f'{_CURL} {_FLAG_U} "alice:{REDACTION_SENTINEL}" https://example.test',
        ),
    ],
    ids=[
        "single-quoted-double-quote-inside",
        "double-quoted-single-quote-inside",
        "whole-single-quoted-double-quote-inside",
        "whole-double-quoted-single-quote-inside",
    ],
)
def test_quoted_password_containing_the_other_quote_is_redacted(text: str, expected: str) -> None:
    assert redact_secrets(text) == expected


@pytest.mark.parametrize(
    ("password", "expected"),
    [
        (
            "pa'ss",
            f"db {_SCHEME}://{_USER}:{REDACTION_SENTINEL}@host/db configured",
        ),
        (
            'pa"ss',
            f"db {_SCHEME}://{_USER}:{REDACTION_SENTINEL}@host/db configured",
        ),
    ],
    ids=["single-quote-in-url-password", "double-quote-in-url-password"],
)
def test_url_userinfo_password_containing_a_quote_is_redacted(password: str, expected: str) -> None:
    text = f"db {_SCHEME}://{_USER}:{password}@host/db configured"

    assert redact_secrets(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "config password=<redacted>hunter2 host=x",
            f"config {REDACTION_SENTINEL} host=x",
        ),
        (
            'config password="<redacted>hunter2" host=x',
            f"config {REDACTION_SENTINEL} host=x",
        ),
        (
            "config password=<redacted> host=x",
            "config password=<redacted> host=x",
        ),
        (
            "config password=<redacted>-hunter2 host=x",
            f"config {REDACTION_SENTINEL} host=x",
        ),
        (
            "config token=<redacted>hunter2 host=x",
            f"config {REDACTION_SENTINEL} host=x",
        ),
        (
            'config token="<redacted>hunter2" host=x',
            f"config {REDACTION_SENTINEL} host=x",
        ),
        (
            "config secret=<redacted>hunter2 host=x",
            f"config {REDACTION_SENTINEL} host=x",
        ),
        (
            "config api_key=<redacted>hunter2 host=x",
            f"config {REDACTION_SENTINEL} host=x",
        ),
        (
            "config credential=<redacted>hunter2 host=x",
            f"config {REDACTION_SENTINEL} host=x",
        ),
        (
            "config token=<redacted> host=x",
            "config token=<redacted> host=x",
        ),
    ],
    ids=[
        "unquoted-sentinel-prefix",
        "quoted-sentinel-prefix",
        "exact-sentinel",
        "hyphen-suffix",
        "token-unquoted-sentinel-prefix",
        "token-quoted-sentinel-prefix",
        "secret-unquoted-sentinel-prefix",
        "api-key-unquoted-sentinel-prefix",
        "credential-unquoted-sentinel-prefix",
        "token-exact-sentinel",
    ],
)
def test_sentinel_prefix_does_not_escape_assignment_redaction(text: str, expected: str) -> None:
    assert redact_secrets(text) == expected


def test_a_trailing_backslash_in_userinfo_password_is_redacted() -> None:
    text = f"{_CURL} {_FLAG_U} {_USER}:secret\\"

    expected = f"{_CURL} {_FLAG_U} {_USER}:{REDACTION_SENTINEL}"

    assert redact_secrets(text) == expected


def test_long_shell_words_do_not_make_cli_redaction_slow() -> None:
    long_flag = "wget --password=" + "x" * 100_000 + " https://example.test/file"
    long_user = "curl -u " + r"\a" * 50_000 + " https://example.test/file"
    long_joined = "wget --password='" + "x" * 100_000 + "'y https://example.test/file"

    started = time.monotonic()
    flag_redacted = redact_secrets(long_flag)
    user_redacted = redact_secrets(long_user)
    joined_redacted = redact_secrets(long_joined)
    elapsed = time.monotonic() - started

    assert flag_redacted == f"wget --password={REDACTION_SENTINEL} https://example.test/file"
    assert user_redacted.startswith("curl -u " + r"\a" * 50_000)
    assert joined_redacted == f"wget --password={REDACTION_SENTINEL} https://example.test/file"
    assert elapsed < 5.0


@pytest.mark.parametrize(
    "scheme",
    [
        "https",
        "http",
        "mysql",
        "postgres",
        "postgresql",
        "redis",
        "rediss",
        "amqp",
        "mongodb+srv",
        "git+https",
    ],
)
def test_url_userinfo_redacts_the_password_and_keeps_scheme_user_host(scheme: str) -> None:
    text = f"{scheme}://alice:{_PW}@db.example.test:5432/prod"

    redacted = redact_secrets(text)

    assert _PW not in redacted
    assert redacted == f"{scheme}://alice:{REDACTION_SENTINEL}@db.example.test:5432/prod"


def test_database_url_and_git_remote_userinfo_are_redacted() -> None:
    database_url = f"DATABASE_URL=postgres://app:{_PW}@db.example.test:5432/prod"
    remote_line = f"origin\thttps://alice:{_PW}@github.com/org/repo.git (fetch)"

    redacted_db = redact_secrets(database_url)
    redacted_remote = redact_secrets(remote_line)

    assert _PW not in redacted_db
    assert "postgres://app:" in redacted_db
    assert "db.example.test:5432/prod" in redacted_db
    assert _PW not in redacted_remote
    assert "https://alice:" in redacted_remote
    assert "github.com/org/repo.git" in redacted_remote


@pytest.mark.parametrize(
    "text",
    [
        "origin\tgit@github.com:org/repo.git (fetch)",
        "remote ssh://git@host:22/x",
        "contact user@example.com for help",
        "http://host:8080/path",
        "pkg:pypi/requests@2.31.0",
    ],
    ids=["scp-remote", "ssh-no-password", "email", "host-port", "purl"],
)
def test_userinfo_near_misses_are_unchanged(text: str) -> None:
    assert redact_secrets(text) == text


@pytest.mark.parametrize("prefix", ["wget --password=", "curl -u alice:", "curl --user=alice:"])
@pytest.mark.parametrize("value", [r"pa\ ss", r"\ secret", r"pa\\ss", r"pa\"ss", r"pa\ ss\ word"])
def test_redacts_complete_shell_escaped_password(prefix: str, value: str) -> None:
    suffix = " --verbose https://example.test"
    assert redact_secrets(prefix + value + suffix) == prefix + REDACTION_SENTINEL + suffix


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            f"{_CURL} {_FLAG_U} '{_USER}:{_PW}'joined --verbose https://example.test",
            f"{_CURL} {_FLAG_U} '{_USER}:{REDACTION_SENTINEL}' --verbose https://example.test",
        ),
        (
            f'{_CURL} {_FLAG_U} "{_USER}:{_PW}"joined --verbose https://example.test',
            f'{_CURL} {_FLAG_U} "{_USER}:{REDACTION_SENTINEL}" --verbose https://example.test',
        ),
        (
            f"{_CURL} {_FLAG_U} '{_USER}:{_PW}'\\ tail --verbose https://example.test",
            f"{_CURL} {_FLAG_U} '{_USER}:{REDACTION_SENTINEL}' --verbose https://example.test",
        ),
        (
            f'{_CURL} {_FLAG_U} "{_USER}:{_PW}"\\ tail --verbose https://example.test',
            f'{_CURL} {_FLAG_U} "{_USER}:{REDACTION_SENTINEL}" --verbose https://example.test',
        ),
        (
            f"{_CURL} {_FLAG_U} 'ali'ce:{_PW} --verbose https://example.test",
            f"{_CURL} {_FLAG_U} 'ali'ce:{REDACTION_SENTINEL} --verbose https://example.test",
        ),
        (
            f"{_CURL} {_FLAG_U} al'ice':{_PW} --verbose https://example.test",
            f"{_CURL} {_FLAG_U} al'ice':{REDACTION_SENTINEL} --verbose https://example.test",
        ),
        (
            f"{_CURL} {_FLAG_U} alice':'{_PW} --verbose https://example.test",
            f"{_CURL} {_FLAG_U} alice:{REDACTION_SENTINEL} --verbose https://example.test",
        ),
        (
            f"{_CURL} {_FLAG_U} '{_USER}'':'{_PW} --verbose https://example.test",
            f"{_CURL} {_FLAG_U} '{_USER}':{REDACTION_SENTINEL} --verbose https://example.test",
        ),
        (
            f'{_CURL} {_FLAG_U} "{_USER}"' + f"':{chr(39)}{_PW} --verbose https://example.test",
            f'{_CURL} {_FLAG_U} "{_USER}":{REDACTION_SENTINEL} --verbose https://example.test',
        ),
        (
            f"{_CURL} {_FLAG_U} al'ice:{_PW}' --verbose https://example.test",
            f"{_CURL} {_FLAG_U} al'ice:{REDACTION_SENTINEL}' --verbose https://example.test",
        ),
        (
            f"{_CURL} {_FLAG_U} user:'pa ss'\\ tail --verbose https://example.test",
            f"{_CURL} {_FLAG_U} user:{REDACTION_SENTINEL} --verbose https://example.test",
        ),
        (
            f'{_CURL} {_FLAG_U} bob:ab"cd" --verbose https://example.test',
            f"{_CURL} {_FLAG_U} bob:{REDACTION_SENTINEL} --verbose https://example.test",
        ),
        (
            "wget --password='ab'cd --verbose https://example.test",
            f"wget --password={REDACTION_SENTINEL} --verbose https://example.test",
        ),
        (
            "wget --password=ab'cd'ef --verbose https://example.test",
            f"wget --password={REDACTION_SENTINEL} --verbose https://example.test",
        ),
    ],
    ids=[
        "outer-single-quoted-joined",
        "outer-double-quoted-joined",
        "outer-single-quoted-escaped-tail",
        "outer-double-quoted-escaped-tail",
        "single-quoted-user-fragment",
        "double-quoted-user-fragment",
        "quoted-colon-separator",
        "quoted-user-and-quoted-colon",
        "double-quoted-user-and-quoted-colon",
        "colon-inside-quoted-user-fragment",
        "quoted-userinfo-joined",
        "userinfo-quoted-joined",
        "flag-quoted-joined",
        "flag-unquoted-quoted-joined",
    ],
)
def test_redacts_whole_shell_word_when_quoted_and_unquoted_pieces_join(
    text: str, expected: str
) -> None:
    redacted = redact_secrets(text)

    assert redacted == expected
    assert "tail" not in redacted
    assert "cd" not in redacted


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            f"wget --password=sec{_CONTINUATION}ret --verbose https://example.test",
            f"wget --password={REDACTION_SENTINEL} --verbose https://example.test",
        ),
        (
            f"wget --password={_CONTINUATION}hunter2 --verbose https://example.test",
            f"wget --password={REDACTION_SENTINEL} --verbose https://example.test",
        ),
        (
            f"wget --password='sec{_CONTINUATION}ret' --verbose https://example.test",
            f"wget --password='{REDACTION_SENTINEL}' --verbose https://example.test",
        ),
        (
            f'wget --password="sec{_CONTINUATION}ret" --verbose https://example.test',
            f'wget --password="{REDACTION_SENTINEL}" --verbose https://example.test',
        ),
        (
            f"{_CURL} {_FLAG_U} {_USER}:sec{_CONTINUATION}ret --verbose https://example.test",
            f"{_CURL} {_FLAG_U} {_USER}:{REDACTION_SENTINEL} --verbose https://example.test",
        ),
        (
            f'{_CURL} {_FLAG_U} {_USER}:"sec{_CONTINUATION}ret" --verbose https://example.test',
            f'{_CURL} {_FLAG_U} {_USER}:"{REDACTION_SENTINEL}" --verbose https://example.test',
        ),
        (
            f"{_CURL} {_FLAG_U} '{_USER}:sec{_CONTINUATION}ret' --verbose https://example.test",
            f"{_CURL} {_FLAG_U} '{_USER}:{REDACTION_SENTINEL}' --verbose https://example.test",
        ),
        (
            f'{_CURL} {_FLAG_U} "{_USER}:sec{_CONTINUATION}ret" --verbose https://example.test',
            f'{_CURL} {_FLAG_U} "{_USER}:{REDACTION_SENTINEL}" --verbose https://example.test',
        ),
    ],
    ids=[
        "flag-unquoted",
        "flag-leading-continuation",
        "flag-single-quoted",
        "flag-double-quoted",
        "userinfo-unquoted",
        "userinfo-quoted-password",
        "userinfo-single-quoted-credential",
        "userinfo-double-quoted-credential",
    ],
)
def test_a_line_continuation_stays_inside_the_credential_word(text: str, expected: str) -> None:
    redacted = redact_secrets(text)

    assert redacted == expected
    assert "ret" not in redacted
    assert "hunter2" not in redacted


def test_url_userinfo_password_does_not_cross_a_closing_quote_in_compact_json() -> None:
    text = '{"url":"https://example.com:443","email":"a@b.com"}'

    assert redact_known_secret_patterns(text) == text
    assert redact_secrets(f"payload {text}") == f"payload {text}"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            '{"url":"https://example.com:pa\'ss@host/path"}',
            f'{{"url":"https://example.com:{REDACTION_SENTINEL}@host/path"}}',
        ),
        (
            '{"url":\'https://example.com:pa"ss@host/path\'}',
            f"{{\"url\":'https://example.com:{REDACTION_SENTINEL}@host/path'}}",
        ),
    ],
    ids=["single-quote-in-double-quoted-url", "double-quote-in-single-quoted-url"],
)
def test_quoted_url_userinfo_password_with_a_quote_is_redacted(text: str, expected: str) -> None:
    assert redact_secrets(text) == expected


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        (r'payload {"url":"https://alice:pa\"ss@host/path"}', r"pa\"ss"),
        (r"payload {'url':'https://alice:pa\'ss@host/path'}", r"pa\'ss"),
        (r'payload "https://alice:pa\"ss@host/path"', r"pa\"ss"),
        (r"payload 'https://alice:pa\'ss@host/path'", r"pa\'ss"),
    ],
    ids=[
        "double-quoted-json-field",
        "single-quoted-json-field",
        "double-quoted-url",
        "single-quoted-url",
    ],
)
def test_escaped_wrapper_quote_in_url_password_is_redacted(text: str, secret: str) -> None:
    assert redact_secrets(text) == text.replace(secret, REDACTION_SENTINEL)


@pytest.mark.parametrize(
    "text",
    [
        '"note https://example.com:443","email":"a@b.com"',
        "'note https://example.com:443','email':'a@b.com'",
        '["note https://example.com:443","a@b.com"]',
        "['note https://example.com:443','a@b.com']",
        '{"note":"note https://example.com:443","email":"a@b.com"}',
        "{'note':'note https://example.com:443','email':'a@b.com'}",
    ],
    ids=[
        "prefixed-double-quoted-field",
        "prefixed-single-quoted-field",
        "double-quoted-array",
        "single-quoted-array",
        "double-quoted-object-field",
        "single-quoted-object-field",
    ],
)
def test_prefixed_url_candidate_stops_at_a_structured_closing_quote(text: str) -> None:
    """A closing quote followed by , : ] or } cannot be part of a URL password.

    Compact JSON and similar structured text closes a field with `",` or `":`
    (or `"]`/`"}` for arrays and objects). Stopping an unwrapped URL candidate
    at such a quote keeps it from treating the next field's `@` as its userinfo
    terminator, while a quote followed by ordinary password characters remains
    part of the password.
    """
    assert redact_known_secret_patterns(text) == text
    assert redact_secrets(f"payload {text}") == f"payload {text}"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            f'{_SCHEME}://u:pa"ss@db/x',
            f"{_SCHEME}://u:{REDACTION_SENTINEL}@db/x",
        ),
        (
            f"{_SCHEME}://u:pa'ss@db/x",
            f"{_SCHEME}://u:{REDACTION_SENTINEL}@db/x",
        ),
        (
            f'{{"u":"{_SCHEME}://u:pa\\"ss@db/x"}}',
            f'{{"u":"{_SCHEME}://u:{REDACTION_SENTINEL}@db/x"}}',
        ),
        (
            f'x "{_SCHEME}://u:secret@db/x" y',
            f'x "{_SCHEME}://u:{REDACTION_SENTINEL}@db/x" y',
        ),
    ],
    ids=[
        "double-quote-in-password",
        "single-quote-in-password",
        "escaped-quote-in-json-field",
        "quoted-url-field-keeps-surroundings",
    ],
)
def test_url_password_quote_boundary_keeps_quotes_inside_passwords(
    text: str, expected: str
) -> None:
    assert redact_secrets(text) == expected


_EMPTY_USERINFO_CREDENTIALS = (
    pytest.param("alice:", id="colon-only"),
    pytest.param('alice:""', id="double-quoted-empty"),
    pytest.param("alice:''", id="single-quoted-empty"),
    pytest.param("alice:\"\"''", id="mixed-empty-quotes"),
)


@pytest.mark.parametrize(
    "prefix",
    ["curl -u ", "curl -u", "curl --user ", "curl --user=", "curl --proxy-user "],
    ids=["dash-u-space", "dash-u-glued", "user-space", "user-equals", "proxy-user-space"],
)
@pytest.mark.parametrize("credential", _EMPTY_USERINFO_CREDENTIALS)
@pytest.mark.parametrize("suffix", [" http://x", ""], ids=["with-url", "end-of-line"])
def test_empty_cli_userinfo_password_stays_unchanged(
    prefix: str, credential: str, suffix: str
) -> None:
    """An empty password value in curl/wget userinfo options is not a secret."""
    text = prefix + credential + suffix

    assert redact_known_secret_patterns(text) == text
    assert redact_secrets(text) == text


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "curl --proxy-user=alice: http://x",
            "curl <redacted>: http://x",
        ),
        ("curl --proxy-user=alice:", "curl <redacted>:"),
        (
            'curl --proxy-user=alice:"" http://x',
            'curl <redacted>:"" http://x',
        ),
        ('curl --proxy-user=alice:""', 'curl <redacted>:""'),
        (
            "curl --proxy-user=alice:'' http://x",
            "curl <redacted>:'' http://x",
        ),
        ("curl --proxy-user=alice:''", "curl <redacted>:''"),
        (
            "curl --proxy-user=alice:\"\"'' http://x",
            "curl <redacted>:\"\"'' http://x",
        ),
        ("curl --proxy-user=alice:\"\"''", "curl <redacted>:\"\"''"),
    ],
    ids=[
        "colon-with-url",
        "colon-end-of-line",
        "double-quoted-empty-with-url",
        "double-quoted-empty-end-of-line",
        "single-quoted-empty-with-url",
        "single-quoted-empty-end-of-line",
        "mixed-empty-quotes-with-url",
        "mixed-empty-quotes-end-of-line",
    ],
)
def test_empty_proxy_user_equals_password_keeps_test_baseline(text: str, expected: str) -> None:
    """The option token is pre-existing entropy text; only its old entropy pass applies."""
    assert redact_known_secret_patterns(text) == text
    assert redact_secrets(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        _cli(_FLAG_U, '"alice:"', "http://x"),
        "curl -u 'alice:' http://x",
        'curl --user "alice:"',
        "curl --user='alice:'",
    ],
    ids=[
        "whole-credential-double-quoted",
        "whole-credential-single-quoted",
        "user-whole-credential-double-quoted",
        "user-equals-whole-credential-single-quoted",
    ],
)
def test_quoted_whole_cli_credential_with_empty_password_is_unchanged(text: str) -> None:
    assert redact_known_secret_patterns(text) == text
    assert redact_secrets(text) == text


@pytest.mark.parametrize(
    "prefix",
    [
        "wget --password=",
        "wget --http-password=",
        "wget --proxy-password=",
        "wget --password ",
        "wget --http-password ",
    ],
    ids=[
        "password-equals",
        "http-password-equals",
        "proxy-password-equals",
        "password-space",
        "http-password-space",
    ],
)
@pytest.mark.parametrize(
    "credential",
    [
        pytest.param('""', id="double-quoted-empty"),
        pytest.param("''", id="single-quoted-empty"),
        pytest.param('""""', id="double-quoted-pair-empty"),
        pytest.param("''''", id="single-quoted-pair-empty"),
        pytest.param("\"\"''", id="mixed-empty-quotes"),
    ],
)
@pytest.mark.parametrize("suffix", [" http://x", ""], ids=["with-url", "end-of-line"])
def test_empty_cli_password_flag_value_stays_unchanged(
    prefix: str, credential: str, suffix: str
) -> None:
    """Quoted empty password-flag values stay as they are on test."""
    text = prefix + credential + suffix

    assert redact_known_secret_patterns(text) == text
    assert redact_secrets(text) == text


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            'wget --proxy-password "" http://x',
            'wget <redacted> "" http://x',
        ),
        ('wget --proxy-password ""', 'wget <redacted> ""'),
        (
            "wget --proxy-password '' http://x",
            "wget <redacted> '' http://x",
        ),
        ("wget --proxy-password ''", "wget <redacted> ''"),
        (
            "wget --proxy-password \"\"'' http://x",
            "wget <redacted> \"\"'' http://x",
        ),
        ("wget --proxy-password \"\"''", "wget <redacted> \"\"''"),
    ],
    ids=[
        "double-quoted-empty-with-url",
        "double-quoted-empty-end-of-line",
        "single-quoted-empty-with-url",
        "single-quoted-empty-end-of-line",
        "mixed-empty-quotes-with-url",
        "mixed-empty-quotes-end-of-line",
    ],
)
def test_empty_proxy_password_flag_after_space_keeps_test_baseline(
    text: str, expected: str
) -> None:
    """The option name itself is redacted by the pre-existing pass on test."""
    assert redact_known_secret_patterns(text) == text
    assert redact_secrets(text) == expected


def test_url_with_empty_password_keeps_test_baseline() -> None:
    """A bare URL with an empty password is fully redacted by the existing entropy pass."""
    text = "https://alice:@host/x"

    assert redact_known_secret_patterns(text) == text
    assert redact_secrets(text) == REDACTION_SENTINEL


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            'curl -u alice:""secret http://x',
            "curl -u alice:<redacted> http://x",
        ),
        (
            "curl -u alice:''secret http://x",
            "curl -u alice:<redacted> http://x",
        ),
        ('curl -u alice:""secret', "curl -u alice:<redacted>"),
        ("curl -u alice:''secret", "curl -u alice:<redacted>"),
        (
            'curl --user=alice:""secret http://x',
            "curl --user=alice:<redacted> http://x",
        ),
        (
            'curl --proxy-user alice:""secret http://x',
            "curl --proxy-user alice:<redacted> http://x",
        ),
        (
            'wget --password=""secret http://x',
            "wget --password=<redacted> http://x",
        ),
        (
            "wget --password=''secret http://x",
            "wget --password=<redacted> http://x",
        ),
        (
            'curl -u alice:""\\ secret http://x',
            "curl -u alice:<redacted> http://x",
        ),
        (
            "curl -u alice:''\\ secret http://x",
            "curl -u alice:<redacted> http://x",
        ),
        (
            'wget --password=""\\ secret http://x',
            "wget --password=<redacted> http://x",
        ),
        (
            'curl -u alice:""sec\\\nret http://x',
            "curl -u alice:<redacted> http://x",
        ),
        (
            "curl -u alice:''sec\\\nret http://x",
            "curl -u alice:<redacted> http://x",
        ),
        (
            'wget --password=""sec\\\nret http://x',
            "wget --password=<redacted> http://x",
        ),
        (
            "wget --password=''sec\\\nret http://x",
            "wget --password=<redacted> http://x",
        ),
        (
            _cli(_FLAG_U, "\"alice:''\"", "http://x"),
            _cli(_FLAG_U, f'"alice:{REDACTION_SENTINEL}"', "http://x"),
        ),
    ],
    ids=[
        "userinfo-double-empty-prefix-with-url",
        "userinfo-single-empty-prefix-with-url",
        "userinfo-double-empty-prefix-end-of-line",
        "userinfo-single-empty-prefix-end-of-line",
        "user-equals-double-empty-prefix",
        "proxy-user-double-empty-prefix",
        "flag-double-empty-prefix",
        "flag-single-empty-prefix",
        "userinfo-double-empty-prefix-escaped-space",
        "userinfo-single-empty-prefix-escaped-space",
        "flag-double-empty-prefix-escaped-space",
        "userinfo-double-empty-prefix-continuation",
        "userinfo-single-empty-prefix-continuation",
        "flag-double-empty-prefix-continuation",
        "flag-single-empty-prefix-continuation",
        "quoted-literal-single-quotes-in-password",
    ],
)
def test_nonempty_password_starting_with_empty_quoted_part_stays_redacted(
    text: str, expected: str
) -> None:
    """Only a logically empty password is left alone; any character after it redacts."""
    assert redact_secrets(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            '{"url":"https://alice:pa\\"ss@host/x"}',
            '{"url":"https://alice:<redacted>@host/x"}',
        ),
        (
            '{"url":"https://alice:pa\'ss@host/x"}',
            '{"url":"https://alice:<redacted>@host/x"}',
        ),
        (
            'https://alice:pa"ss@host/x',
            "https://alice:<redacted>@host/x",
        ),
        (
            "https://alice:pa'ss@host/x",
            "https://alice:<redacted>@host/x",
        ),
    ],
    ids=[
        "json-escaped-double-quote",
        "json-single-quote",
        "unwrapped-double-quote",
        "unwrapped-single-quote",
    ],
)
def test_quotes_inside_nonempty_url_password_stay_redacted(text: str, expected: str) -> None:
    assert redact_secrets(text) == expected
