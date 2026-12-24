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
    "secrets.prod.yaml",
    "config/secrets.staging.json",
    "Secrets.Local.YML",
    # The rule reads only the first and last name parts, so this is a match too.
    "secrets.py.yaml",
]

#: Private keys under a suffixed name: any ``id_<type>*`` that is not ``*.pub``.
KEY_PREFIXES = [
    "id_rsa_deploy",
    "deploy/id_rsa-ci",
    "id_dsa.old",
    "id_ecdsa_work",
    "keys/id_ed25519_github",
]

#: Trailing spaces and dots do not hide a name.
TRAILING = [
    ".netrc ",
    ".npmrc.",
    "id_rsa ",
    "server.pem.",
    "secrets.yaml . ",
    ".aws/credentials.",
    ".env ",
    ".mergecraft/config.local.yaml ",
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
    "aws/credentials.py",
    "kube/config",
    "service-account.yaml",
    "netrc.py",
    "npmrc.md",
    "src/keys.py",
    "monkey.txt",
    "id_rsa_deploy.pub",
    "keys/id_ed25519_github.pub",
    "id_rsa.pub. ",
    "secretsmanager.yaml",
    "secrets.yaml.md",
    "my_id_rsa.txt",
    "terraform.tfvars.example",
    "prod.tfvars.sample",
    "config/terraform.tfstate.backup.sample",
]

#: Terraform and Packer variable/state names that commonly hold secrets (D5).
TERRAFORM_EXACT_NAMES = [
    "terraform.tfvars",
    "terraform.tfvars.json",
    "terraform.tfstate",
    "terraform.tfstate.backup",
]

TERRAFORM_SUFFIXES = [
    "dev.tfvars",
    "prod.tfvars.json",
    "staging.auto.tfvars",
    "staging.auto.tfvars.json",
    "state.tfstate",
    "state.tfstate.backup",
    "release.pkrvars.hcl",
]

TERRAFORM_CASED = [
    "PROD.TFVARS",
    "prod.TFVARS.JSON",
    "PROD.AUTO.TFVARS",
    "STATE.TFSTATE",
    "RELEASE.PKRVARS.HCL",
]

#: Every D5 name and suffix at the root and in a subdirectory, plus case spellings.
TERRAFORM_PATHS = [
    path
    for name in [*TERRAFORM_EXACT_NAMES, *TERRAFORM_SUFFIXES, *TERRAFORM_CASED]
    for path in (name, f"nested/dir/{name}", f"env/prod/{name}")
]


@pytest.mark.parametrize("rel", EXACT_NAMES)
def test_exact_names_are_credential_files(tmp_path: Path, rel: str) -> None:
    assert is_credential_file(rel, root=tmp_path) is True
    assert is_credential_file(f"nested/dir/{rel}", root=tmp_path) is True


@pytest.mark.parametrize("rel", SUFFIXES)
def test_key_and_keystore_suffixes_are_credential_files(tmp_path: Path, rel: str) -> None:
    assert is_credential_file(rel, root=tmp_path) is True


@pytest.mark.parametrize("rel", DIRECTORY_RULES)
def test_tool_directory_files_are_credential_files(tmp_path: Path, rel: str) -> None:
    assert is_credential_file(rel, root=tmp_path) is True


@pytest.mark.parametrize("rel", PATTERNS)
def test_patterned_names_are_credential_files(tmp_path: Path, rel: str) -> None:
    assert is_credential_file(rel, root=tmp_path) is True


@pytest.mark.parametrize("rel", KEY_PREFIXES)
def test_suffixed_private_key_names_are_credential_files(tmp_path: Path, rel: str) -> None:
    assert is_credential_file(rel, root=tmp_path) is True


@pytest.mark.parametrize("rel", TRAILING)
def test_trailing_spaces_and_dots_do_not_hide_a_name(tmp_path: Path, rel: str) -> None:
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


@pytest.mark.parametrize("rel", TERRAFORM_PATHS)
def test_terraform_and_packer_variable_and_state_files_are_credential_files(
    tmp_path: Path, rel: str
) -> None:
    """Every Terraform/Packer variable and state name is withheld at any depth."""
    assert is_credential_file(rel, root=tmp_path) is True


@pytest.mark.parametrize(
    "rel",
    ["terraform.tfvars.example", "prod.tfvars.sample", "release.auto.tfvars.example"],
)
def test_tfvars_example_and_sample_names_stay_source(tmp_path: Path, rel: str) -> None:
    """Characterisation: example and sample files are not real variable files."""
    assert is_credential_file(rel, root=tmp_path) is False


KUBECONFIG_FILES = [
    "kubeconfig",
    ".kubeconfig",
    "kubeconfig.yaml",
    "kubeconfig.yml",
    "prod.kubeconfig",
    "kubeconfig-prod",
    "kubeconfig.dev",
    "nested/PROD.KUBECONFIG",
    "nested/KUBECONFIG-PROD",
]

KUBECONFIG_SOURCE_FILES = [
    "kubeconfig.go",
    "test_kubeconfig.py",
    "kubeconfig_loader.ts",
    "docs/kubeconfig.md",
    "src/kubeconfig.ts",
    "kubeconfig.py",
    "kubeconfig.md",
    "kubeconfig.json.md",
    "kubeconfig_test.go",
]


@pytest.mark.parametrize("rel", KUBECONFIG_FILES)
def test_kubeconfig_files_are_credential_files(tmp_path: Path, rel: str) -> None:
    assert is_credential_file(rel, root=tmp_path) is True


@pytest.mark.parametrize("rel", KUBECONFIG_SOURCE_FILES)
def test_kubeconfig_source_and_document_names_stay_source(tmp_path: Path, rel: str) -> None:
    assert is_credential_file(rel, root=tmp_path) is False


def test_nested_stores(tmp_path: Path) -> None:
    from mergecraft.utils.credential_files import is_credential_file

    for name in [
        ".htpasswd",
        "kubeconfig",
        ".kubeconfig",
        "kubeconfig.dev",
        "prod.env",
        "app.env",
        "credentials",
        ".cargo/credentials.toml",
        ".config/gh/hosts.yml",
        "application_default_credentials.json",
        "client_secret_x.json",
        "auth.json",
        "token.json",
        ".m2/settings.xml",
        "secrets.ini",
        "secrets.properties",
        "a.p8",
        "a.ppk",
        "a.pkcs12",
        "a.ovpn",
        ".s3cfg",
        ".boto",
        ".vault-token",
        ".terraformrc",
        ".azure/accessTokens.json",
    ]:
        assert is_credential_file("nested/" + name.upper(), root=tmp_path), name
        for suffix in (".sample", ".pub", ".example", ".template"):
            assert not is_credential_file(name + suffix, root=tmp_path)
    for name in ("settings.xml", "hosts.yml", "credentials.toml", "secrets.py"):
        assert not is_credential_file(name, root=tmp_path)


#: Names tools and consoles give to downloaded or stored credentials.
STORED_CREDENTIAL_NAMES = [
    "service_account.json",
    "service_account_prod.json",
    "serviceAccountKey.json",
    "serviceAccountKey-prod.json",
    "credentials.yml",
    "credentials.yaml",
    "credentials.csv",
    "credentials.json",
    "secret.yml",
    "secret.yaml",
    "secret.json",
    ".claude/.credentials.json",
    ".mylogin.cnf",
    "rclone.conf",
    ".config/rclone/rclone.conf",
]


@pytest.mark.xfail(reason="green after W4", strict=True)
def test_stored_credential_names_are_credential_files(tmp_path: Path) -> None:
    missed = [
        spelling
        for name in STORED_CREDENTIAL_NAMES
        for spelling in (name, f"nested/dir/{name}", name.upper(), f"{name}. ")
        if not is_credential_file(spelling, root=tmp_path)
    ]
    assert missed == []


@pytest.mark.parametrize("suffix", [".pub", ".example", ".sample", ".template", ".md"])
def test_examples_of_stored_credentials_stay_source(tmp_path: Path, suffix: str) -> None:
    withheld = [
        name for name in STORED_CREDENTIAL_NAMES if is_credential_file(name + suffix, root=tmp_path)
    ]
    assert withheld == []


@pytest.mark.parametrize(
    "rel",
    [
        "service_account.py",
        "service_account.yaml",
        "serviceAccountKey.ts",
        "credentials.py",
        "credentials.go",
        "credentials_test.json",
        "secret.go",
        "secret.py",
        "secret_store.json",
        ".credentials.json",
        "rclone.md",
        "rclone.conf.go",
        "mylogin.cnf",
    ],
)
def test_names_close_to_stored_credentials_stay_source(tmp_path: Path, rel: str) -> None:
    assert is_credential_file(rel, root=tmp_path) is False
