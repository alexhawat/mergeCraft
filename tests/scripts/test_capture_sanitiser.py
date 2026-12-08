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


@pytest.mark.xfail(reason="green after W2: the sanitiser is not written yet", strict=True)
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


@pytest.mark.xfail(reason="green after W2: the sanitiser is not written yet", strict=True)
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


@pytest.mark.xfail(reason="green after W2: the sanitiser is not written yet", strict=True)
def test_the_same_value_maps_to_the_same_placeholder() -> None:
    module = _sanitiser()

    content = _content(module, f"{_EMAIL} then again {_EMAIL}")

    first, second = content.split(" then again ")
    assert first == second


@pytest.mark.xfail(reason="green after W2: the sanitiser is not written yet", strict=True)
def test_an_email_becomes_an_example_invalid_address() -> None:
    module = _sanitiser()

    content = _content(module, f"committer {_EMAIL} signed off")

    assert _EMAIL not in content
    assert "@example.invalid" in content


@pytest.mark.xfail(reason="green after W2: the sanitiser is not written yet", strict=True)
def test_a_private_hostname_is_replaced_and_public_api_hosts_are_kept() -> None:
    module = _sanitiser()

    content = _content(
        module,
        f"https://{_PRIVATE_HOST}/v1/chat and https://api.github.com/repos/acme/demo",
    )

    assert _PRIVATE_HOST not in content
    assert "example.invalid" in content
    assert "https://api.github.com/" in content


@pytest.mark.xfail(reason="green after W2: the sanitiser is not written yet", strict=True)
def test_a_local_path_becomes_the_workdir_placeholder() -> None:
    module = _sanitiser()

    content = _content(module, f"cwd={_HOME_PATH}/src")

    assert "/home/alice" not in content
    assert "<WORKDIR>" in content


@pytest.mark.xfail(reason="green after W2: the sanitiser is not written yet", strict=True)
def test_a_private_ipv4_address_becomes_documentation_range() -> None:
    module = _sanitiser()

    content = _content(module, f"listening on {_PRIVATE_IP}:8080")

    assert _PRIVATE_IP not in content
    assert "192.0.2." in content


@pytest.mark.xfail(reason="green after W2: the sanitiser is not written yet", strict=True)
def test_a_repository_slug_becomes_acme_demo() -> None:
    module = _sanitiser()

    content = _content(module, "https://api.github.com/repos/octo-org/secret-name/pulls/1")

    assert "octo-org/secret-name" not in content
    assert "acme/demo" in content


@pytest.mark.xfail(reason="green after W2: the sanitiser is not written yet", strict=True)
def test_the_result_reports_each_rule_with_a_count() -> None:
    module = _sanitiser()

    result = module.sanitise_capture(f"{_GH_TOKEN} {_EMAIL}")

    rules = {entry["rule"]: entry["count"] for entry in result.rules}
    assert rules.get("token", 0) >= 1
    assert rules.get("email", 0) >= 1
    assert all(isinstance(entry["count"], int) for entry in result.rules)


@pytest.mark.xfail(reason="green after W2: the sanitiser is not written yet", strict=True)
@pytest.mark.parametrize(
    "shape",
    ["plain", "json", "url", "base64"],
    ids=["plain", "json", "url", "base64"],
)
def test_a_forbidden_literal_anywhere_refuses_the_write(shape: str) -> None:
    module = _sanitiser()
    literal = "capture secret/value"
    rendered = {
        "plain": literal,
        "json": json.dumps({"notes": literal}),
        "url": urllib.parse.quote(literal, safe=""),
        "base64": base64.b64encode(literal.encode()).decode(),
    }[shape]

    with pytest.raises(module.SanitisationError, match="forbidden literal"):
        module.sanitise_capture(rendered, forbid_literals=(literal,))


@pytest.mark.xfail(reason="green after W2: the sanitiser is not written yet", strict=True)
def test_verify_clean_refuses_residue_and_accepts_placeholders() -> None:
    module = _sanitiser()

    with pytest.raises(module.SanitisationError):
        module.verify_clean(f"residual {_GH_TOKEN}")

    module.verify_clean("committer user-1@example.invalid at host-1.example.invalid")
