"""Names of data files, samples and source files in a local review."""

from pathlib import Path

import pytest

from mergecraft.utils.credential_files import is_credential_file

_STEMS = [
    "credential",
    "credentials",
    "creds",
    "secret",
    "secrets",
    "serviceAccount",
    "service-account",
    "service_account",
    "adminsdk",
    "oauth_creds",
    "oauth-token",
    "apikey",
    "apikeys",
    "keystore",
    "passwd",
]
_EXTENSIONS = [
    "json",
    "yaml",
    "yml",
    "toml",
    "ini",
    "cfg",
    "conf",
    "env",
    "properties",
    "csv",
    "txt",
    "bak",
    "",
]
_EXAMPLES = [
    "serviceAccount.json",
    "gcp-service-account.json",
    "prod-firebase-adminsdk-org.json",
    "credentials.toml",
    "creds.json",
    "prod.secrets.yaml",
    "secrets/prod.yaml",
    ".secrets.toml",
    ".gemini/oauth_creds.json",
    ".databrickscfg",
    "kaggle.json",
    "credentials.json.bak",
    "service-account.yaml",
    "service_account.yaml",
    "credentials_test.json",
    "secret_store.json",
    ".credentials.json",
    ".credentials/deep/production",
    "fixtures/credentials/db.bin",
    "cfg/.secrets/key.txt",
    "nested/.secrets/service",
    "secrets/secret_masking.yml",
    "NESTED/CREDENTIALS/PROD",
    "secrets/keys/prod.bin",
]
_DATA = [f"staging/{stem.upper()}.{ext}".rstrip(".") for stem in _STEMS for ext in _EXTENSIONS]


def test_all_credential_data_names_withheld(tmp_path: Path) -> None:
    names = [*_DATA, *_EXAMPLES]
    assert len(set(names)) >= 158
    assert [name for name in names if not is_credential_file(name, root=tmp_path)] == []


@pytest.mark.parametrize(
    "name",
    [
        "docs/credentials.md",
        "secret_masking.yml",
        "lib/mask_secrets.yml",
        "register_secret.yml",
        "src/secret.py",
        "test/credentials/README.rst",
        "secret.sample.json",
        "prod.creds.template.ini",
        "credentials/example.cfg",
        "secrets/secret.example",
        "sample.service-account.yaml",
        "apikey.ts",
        "monkey.json",
        "keystores.json",
        "credentials.txt.example",
        ".ssh/id_rsa.pub",
        "id_ed25519.pub",
        "kaggle.json.sample",
        "secrets.py",
    ],
)
def test_source_and_example_controls(tmp_path: Path, name: str) -> None:
    assert is_credential_file(name, root=tmp_path) is False


@pytest.mark.parametrize(
    "name",
    [
        ".env.example",
        "fixtures/key.pem",
        "template/private.key",
        ".ssh/id_ed25519",
        "service-account-example.json",
        "fixtures/.env",
        "secrets.sample.yaml",
        "sample/credentials.json",
        "fixtures/id_rsa",
    ],
)
def test_existing_credentials_remain_hidden(tmp_path: Path, name: str) -> None:
    assert is_credential_file(name, root=tmp_path)


def test_review_guide_matches_credential_rules() -> None:
    from mergecraft.utils.credential_files import credential_patterns_markdown

    guide = (Path(__file__).parents[2] / "docs" / "REVIEW-CHECKS.md").read_text(encoding="utf-8")
    assert (
        f"<!-- credential-patterns:start -->\n{credential_patterns_markdown()}\n<!-- credential-patterns:end -->"
        in guide
    )
