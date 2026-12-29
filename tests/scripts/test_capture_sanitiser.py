"""The capture sanitiser (D8) removes every identifier a capture must never carry.

The inputs below are obviously fake: a ``ghp_`` token followed by ``A``s, a
``sk-ant-api03-`` token of filler, a JWT of three base64 segments, a private
hostname in ``.corp``, a home directory, a private IPv4 address and a made-up
provider request id. Each rule rewrites its value; the verify pass refuses an
output that still matches a rule or a forbidden literal; a placeholder is
stable within one capture.
"""

from __future__ import annotations

import base64
import importlib.util
import json
import sys
import urllib.parse
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

if TYPE_CHECKING:
    from types import ModuleType

_SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"

_GH_TOKEN = "ghp_" + "A" * 36
_ANTHROPIC_TOKEN = "sk-ant-api03-" + "B" * 40
_GOOGLE_TOKEN = "AIza" + "C" * 35
_JWT = ".".join(["eyJhbGciOiJIUzI1NiJ9", "eyJzdWIiOiJ0ZXN0In0", "D" * 32])
_BEARER = "Bearer " + "E" * 32
_FINE_GRAINED = "github_pat_" + "F" * 30
_EMAIL = "someone@corp.example"
_PRIVATE_HOST = "build-7.internal.corp"
_HOME_PATH = "/home/alice/work/repo"
_PRIVATE_IP = "10.1.2.3"
_GITHUB_USER = {"id": 4242, "login": "alice", "node_id": "MDQ6VXNlcjQyNDI="}
_PROVIDER_ORG = "org-abc123"
_PROVIDER_MESSAGE = "msg_01ABC"


def _sanitiser() -> ModuleType:
    path = _SCRIPTS / "capture_sanitiser.py"
    assert path.is_file(), "scripts/capture_sanitiser.py is missing"
    spec = importlib.util.spec_from_file_location("capture_sanitiser", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _content(module: ModuleType, value: Any, **kwargs: Any) -> str:
    return module.sanitise_capture(value, **kwargs).content


@pytest.mark.parametrize(
    "secret",
    [_GH_TOKEN, _ANTHROPIC_TOKEN, _GOOGLE_TOKEN, _JWT, _BEARER, _FINE_GRAINED],
    ids=["github", "anthropic", "google", "jwt", "bearer", "fine-grained"],
)
def test_every_token_family_is_removed(secret: str) -> None:
    module = _sanitiser()

    content = _content(module, f"the CLI was handed {secret} and retried")

    assert secret not in content
    module.verify_clean(content)


def test_account_identifiers_become_stable_placeholders() -> None:
    module = _sanitiser()
    payload = {
        "user": _GITHUB_USER,
        "author": dict(_GITHUB_USER),
        "org": _PROVIDER_ORG,
        "message": _PROVIDER_MESSAGE,
    }

    content = _content(module, payload)

    assert "4242" not in content
    assert "MDQ6VXNlcjQyNDI=" not in content
    assert '"alice"' not in content
    assert _PROVIDER_ORG not in content
    assert _PROVIDER_MESSAGE not in content
    rendered = json.loads(content)
    assert rendered["user"] == rendered["author"], "the same user got two placeholders"
    assert set(rendered["user"]) == set(_GITHUB_USER)


def test_the_same_value_maps_to_the_same_placeholder() -> None:
    module = _sanitiser()

    content = _content(module, f"{_EMAIL} then again {_EMAIL}")

    first, second = content.split(" then again ")
    assert first == second


def test_an_email_becomes_an_example_invalid_address() -> None:
    module = _sanitiser()

    content = _content(module, f"committer {_EMAIL} signed off")

    assert _EMAIL not in content
    assert "@example.invalid" in content


def test_a_private_hostname_is_replaced_and_public_api_hosts_are_kept() -> None:
    module = _sanitiser()

    content = _content(
        module,
        f"https://{_PRIVATE_HOST}/v1/chat and https://api.github.com/repos/acme/demo",
    )

    # Exact output: the private host becomes host-1.example.invalid, the public API
    # host and its repository path are untouched.
    assert content == (
        "https://host-1.example.invalid/v1/chat and https://api.github.com/repos/acme/demo"
    )


def test_a_private_hostname_in_free_text_is_replaced() -> None:
    """A host named in prose, not only in a URL, is a leak (WV finding)."""
    module = _sanitiser()

    content = _content(module, f"the run reached {_PRIVATE_HOST} before failing")

    assert _PRIVATE_HOST not in content
    assert "example.invalid" in content


def test_a_local_path_becomes_a_path_placeholder() -> None:
    module = _sanitiser()

    content = _content(module, f"cwd={_HOME_PATH}/src")

    assert "/home/alice" not in content
    assert content == "cwd=<PATH-1>"


def test_the_registered_working_directory_becomes_the_workdir_placeholder() -> None:
    module = _sanitiser()

    content = _content(module, f"cwd={_HOME_PATH}/src", workdirs=[_HOME_PATH])

    assert content == "cwd=<WORKDIR>/src"


def test_a_private_ipv4_address_becomes_documentation_range() -> None:
    module = _sanitiser()

    content = _content(module, f"listening on {_PRIVATE_IP}:8080")

    assert _PRIVATE_IP not in content
    assert "192.0.2." in content


def test_a_repository_slug_becomes_acme_demo() -> None:
    module = _sanitiser()

    content = _content(module, "https://api.github.com/repos/octo-org/secret-name/pulls/1")

    assert "octo-org/secret-name" not in content
    assert "acme/demo" in content


def test_the_result_reports_each_rule_with_a_count() -> None:
    module = _sanitiser()

    result = module.sanitise_capture(f"{_GH_TOKEN} {_EMAIL}")

    rules = {entry["rule"]: entry["count"] for entry in result.rules}
    assert rules.get("token", 0) >= 1
    assert rules.get("email", 0) >= 1
    checked_entries = list(result.rules)
    assert checked_entries
    assert all(isinstance(entry["count"], int) for entry in checked_entries)


@pytest.mark.parametrize("shape", ["plain", "json", "url"], ids=["plain", "json", "url"])
def test_a_forbidden_literal_anywhere_refuses_the_write(shape: str) -> None:
    module = _sanitiser()
    literal = "capture secret/value"
    rendered = {
        "plain": literal,
        "json": json.dumps({"notes": literal}),
        "url": f"seen {urllib.parse.quote(literal, safe='')} done",
    }[shape]

    with pytest.raises(module.SanitisationError, match="forbidden literal"):
        module.sanitise_capture(rendered, forbid_literals=(literal,))


@pytest.mark.parametrize("shape", ["url", "base64"])
def test_verify_clean_refuses_an_encoded_forbidden_literal(shape: str) -> None:
    module = _sanitiser()
    literal = "capture secret/value"
    rendered = {
        "url": urllib.parse.quote(literal, safe=""),
        "base64": base64.b64encode(literal.encode()).decode(),
    }[shape]

    with pytest.raises(module.SanitisationError, match="forbidden literal"):
        module.verify_clean(rendered, forbid_literals=(literal,))


def test_verify_clean_refuses_residue_and_accepts_placeholders() -> None:
    module = _sanitiser()

    with pytest.raises(module.SanitisationError):
        module.verify_clean(f"residual {_GH_TOKEN}")

    module.verify_clean("committer user-1@example.invalid at host-1.example.invalid")


_GITHUB_REVIEW_HTML_URL = (
    "https://github.com/octo-org/secret-name/pull/7#pullrequestreview-1234567890"
)
_GITHUB_PROFILE_URL = "https://github.com/alice"


def test_a_github_web_repository_url_becomes_acme_demo() -> None:
    """A review body's html_url carries the real owner and repo (round 3 finding)."""
    module = _sanitiser()
    payload = {
        "html_url": _GITHUB_REVIEW_HTML_URL,
        "repository_url": "https://api.github.com/repos/octo-org/secret-name",
        "user": {
            "login": "alice",
            "html_url": _GITHUB_PROFILE_URL,
            "url": "https://api.github.com/users/alice",
        },
        "organization": {"url": "https://api.github.com/orgs/octo-org"},
    }

    rendered = json.loads(_content(module, payload))

    assert rendered["html_url"] == "https://github.com/acme/demo/pull/7#pullrequestreview-1"
    assert rendered["repository_url"] == "https://api.github.com/repos/acme/demo"
    login = rendered["user"]["login"]
    assert login.startswith("acct-placeholder-")
    assert rendered["user"]["html_url"] == f"https://github.com/{login}"
    assert rendered["user"]["url"] == f"https://api.github.com/users/{login}"
    org = rendered["organization"]["url"].rsplit("/", 1)[-1]
    assert org.startswith("org-placeholder-")
    rendered_text = json.dumps(rendered)
    assert "octo-org" not in rendered_text
    assert "secret-name" not in rendered_text
    assert "alice" not in rendered_text
    assert "1234567890" not in rendered_text


def test_a_github_profile_url_uses_the_login_placeholder() -> None:
    """The login placeholder and the profile URL must name the same person."""
    module = _sanitiser()
    payload = {
        "user": {"login": "alice", "html_url": _GITHUB_PROFILE_URL},
        "author": {"login": "alice", "html_url": _GITHUB_PROFILE_URL},
    }

    rendered = json.loads(_content(module, payload))

    login = rendered["user"]["login"]
    assert rendered["user"]["html_url"] == f"https://github.com/{login}"
    assert rendered["author"]["html_url"] == rendered["user"]["html_url"]
    assert "alice" not in json.dumps(rendered)


@pytest.mark.parametrize(
    "residue",
    [
        "see https://github.com/octo-org/secret-name/pull/1 for the review",
        "the reviewer is https://github.com/alice",
    ],
    ids=["repository", "profile"],
)
def test_verify_clean_rejects_a_residual_github_owner_or_login(residue: str) -> None:
    """A real slug or login left in a URL path is a leak, not a clean capture."""
    module = _sanitiser()

    with pytest.raises(module.SanitisationError, match=r"repository|account_id"):
        module.verify_clean(residue)


def test_verify_clean_accepts_the_github_placeholders() -> None:
    module = _sanitiser()

    module.verify_clean(
        "review https://github.com/acme/demo/pull/7 and profile https://github.com/acct-placeholder-1"
    )


_AVATAR_URL = "https://avatars.githubusercontent.com/u/4242?v=4"
_GRAVATAR_ID = "abcdef1234567890abcdef1234567890"


def test_an_avatar_url_loses_its_account_id() -> None:
    """The avatar URL repeats the numeric id that login and id already hide (round 3)."""
    module = _sanitiser()
    payload = {
        "user": {"id": 4242, "login": "alice", "avatar_url": _AVATAR_URL},
    }

    rendered = json.loads(_content(module, payload))

    avatar = rendered["user"]["avatar_url"]
    assert "4242" not in json.dumps(rendered)
    assert int(avatar.rsplit("/u/", 1)[-1].split("?")[0]) == rendered["user"]["id"]


def test_a_non_empty_gravatar_id_becomes_a_placeholder() -> None:
    module = _sanitiser()

    rendered = json.loads(_content(module, {"gravatar_id": _GRAVATAR_ID}))

    assert _GRAVATAR_ID not in rendered["gravatar_id"]
    assert rendered["gravatar_id"].endswith("placeholder-1")


def test_an_empty_gravatar_id_stays_empty() -> None:
    module = _sanitiser()

    rendered = json.loads(_content(module, {"gravatar_id": ""}))

    assert rendered["gravatar_id"] == ""


@pytest.mark.parametrize(
    "residue",
    [
        "avatar https://host-1.example.invalid/u/4242?v=4",
        '"gravatar_id": "abcdef1234567890abcdef1234567890"',
    ],
    ids=["avatar-path", "gravatar"],
)
def test_verify_clean_rejects_a_residual_avatar_id(residue: str) -> None:
    module = _sanitiser()

    with pytest.raises(module.SanitisationError, match="account_id"):
        module.verify_clean(residue)
