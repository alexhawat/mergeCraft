"""Which file names mark a credential store (one table, ``credential_files``).

A local review must not send a credential store to the provider. The name list
covers the common stores beyond ``.env``: exact names, key and keystore suffixes,
files that are credentials only inside their tool's directory, and two patterns.
Near-miss names that merely look similar stay ordinary source.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from mergecraft.utils.credential_files import is_credential_file

EXACT_NAMES = [
    ".netrc",
    "_netrc",
    ".npmrc",
    ".yarnrc.yml",
    ".pypirc",
    ".git-credentials",
    ".pgpass",
    ".my.cnf",
    ".dockercfg",
    ".dev.vars",
    "credentials.json",
    "id_rsa",
    "id_dsa",
    "id_ecdsa",
    "id_ed25519",
]

SUFFIXES = [
    "server.pem",
    "tls/server.key",
    "signing.p12",
    "client.pfx",
    "release.jks",
    "app.keystore",
    "vault.kdbx",
]

DIRECTORY_RULES = [
    ".docker/config.json",
    ".aws/credentials",
    ".kube/config",
    ".ssh/id_work",
    ".ssh/config",
    "deploy/.ssh/id_ed25519",
    "home/.aws/credentials",
]

PATTERNS = [
    "service-account.json",
    "service-account-prod.json",
    "secrets.yaml",
    "secrets.yml",
    "config/secrets.json",
    "secrets.toml",
    "secrets.env",
]

NEAR_MISSES = [
    "keynote.md",
    "id_rsa.pub",
    ".ssh/id_ed25519.pub",
    ".ssh/known_hosts",
    "secrets.py",
    "secrets.md",
    "public.pem.md",
    "docs/credentials.md",
    "config.json",
    "aws/credentials",
    "kube/config",
    "service-account.yaml",
    "netrc.py",
    "npmrc.md",
    "src/keys.py",
    "monkey.txt",
]


@pytest.mark.xfail(reason="green after W6", strict=True)
@pytest.mark.parametrize("rel", EXACT_NAMES)
def test_exact_names_are_credential_files(tmp_path: Path, rel: str) -> None:
    assert is_credential_file(rel, root=tmp_path) is True
    assert is_credential_file(f"nested/dir/{rel}", root=tmp_path) is True


@pytest.mark.xfail(reason="green after W6", strict=True)
@pytest.mark.parametrize("rel", SUFFIXES)
def test_key_and_keystore_suffixes_are_credential_files(tmp_path: Path, rel: str) -> None:
    assert is_credential_file(rel, root=tmp_path) is True


@pytest.mark.xfail(reason="green after W6", strict=True)
@pytest.mark.parametrize("rel", DIRECTORY_RULES)
def test_tool_directory_files_are_credential_files(tmp_path: Path, rel: str) -> None:
    assert is_credential_file(rel, root=tmp_path) is True


@pytest.mark.xfail(reason="green after W6", strict=True)
@pytest.mark.parametrize("rel", PATTERNS)
def test_patterned_names_are_credential_files(tmp_path: Path, rel: str) -> None:
    assert is_credential_file(rel, root=tmp_path) is True


@pytest.mark.parametrize("rel", NEAR_MISSES)
def test_near_miss_names_stay_source(tmp_path: Path, rel: str) -> None:
    assert is_credential_file(rel, root=tmp_path) is False


@pytest.mark.parametrize(
    "rel", [".env", ".env.local", ".envrc", "sub/.env.production", ".env.example"]
)
def test_dotenv_spellings_stay_credential_files(tmp_path: Path, rel: str) -> None:
    """The ``.env*`` rule is unchanged, ``.env.example`` included (fail closed)."""
    assert is_credential_file(rel, root=tmp_path) is True


def test_local_settings_overlay_stays_a_credential_file(tmp_path: Path) -> None:
    assert is_credential_file(".mergecraft/config.local.yaml", root=tmp_path) is True
