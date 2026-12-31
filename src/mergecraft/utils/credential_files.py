"""Which paths are credential files, never review input (§C1; D1).

A local review builds its diff from the operator's checkout, and the diff is
sent to the provider. A credential store that is new to the checkout must not
enter that diff. This module is the single definition of "credential file" for
that exclusion, so every review mode agrees.

The rules, one table:

* the basename matches ``.env*`` at any depth (``.env``, ``.env.local``,
  ``.envrc``, and, fail closed, ``.env.example``);
* the basename is a known credential store (``.netrc``, ``.npmrc``,
  ``.pypirc``, ``.git-credentials``, ``.mylogin.cnf``, ``rclone.conf``,
  ``credentials`` as JSON, YAML or CSV, ``secret`` as JSON or YAML, ...);
* the basename starts with ``id_rsa``, ``id_dsa``, ``id_ecdsa`` or
  ``id_ed25519`` and does not end in ``.pub`` (``id_rsa_deploy``);
* the basename ends in a key or keystore suffix (``.pem``, ``.key``, ``.p12``,
  ``.pfx``, ``.jks``, ``.keystore``, ``.kdbx``);
* the basename names a Terraform or Packer variable/state file
  (``terraform.tfvars``, ``terraform.tfvars.json``, ``terraform.tfstate``,
  ``terraform.tfstate.backup``, or a suffix ``.tfvars``, ``.tfvars.json``,
  ``.auto.tfvars``, ``.auto.tfvars.json``, ``.tfstate``, ``.tfstate.backup``,
  ``.pkrvars.hcl``);
* the file is a credential only inside its tool's directory
  (``.docker/config.json``, ``.aws/credentials``, ``.kube/config``,
  ``.claude/.credentials.json``, and any ``.ssh`` file except public keys and
  ``known_hosts``);
* the basename matches ``service-account*.json``, ``service_account*.json`` or
  ``serviceAccountKey*.json``, or starts with ``secrets.``
  and ends in a data suffix (``secrets.yaml``, ``secrets.prod.yaml``);
* the path is ``.mergecraft/config.local.yaml``, the local settings overlay that
  holds provider and model overrides;
* the path resolves to the same file ``MERGECRAFT_ENV`` names.

Names are compared case-insensitively, after trailing spaces and dots are
dropped from each name part. Whether a matching file is withheld also
depends on its history: the diff assembly withholds it only when it is new
relative to the comparison base (see :mod:`mergecraft.utils.offline_diff`).
"""

from __future__ import annotations

import itertools
import os
import re
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable

_LOCAL_CONFIG_REL = ".mergecraft/config.local.yaml"

#: Basenames that are credential stores wherever they live.
_CREDENTIAL_NAMES: frozenset[str] = frozenset(
    {
        ".databrickscfg",
        "kaggle.json",
        ".htpasswd",
        "credentials",
        "application_default_credentials.json",
        "auth.json",
        "token.json",
        ".s3cfg",
        ".boto",
        ".vault-token",
        ".terraformrc",
        ".netrc",
        "_netrc",
        ".npmrc",
        ".yarnrc.yml",
        ".pypirc",
        ".git-credentials",
        ".pgpass",
        ".my.cnf",
        ".mylogin.cnf",
        "rclone.conf",
        ".dockercfg",
        ".envrc",
        ".dev.vars",
        "credentials.json",
        "credentials.yml",
        "credentials.yaml",
        "credentials.csv",
        "secret.json",
        "secret.yml",
        "secret.yaml",
        "id_rsa",
        "id_dsa",
        "id_ecdsa",
        "id_ed25519",
        "terraform.tfvars",
        "terraform.tfvars.json",
        "terraform.tfstate",
        "terraform.tfstate.backup",
    }
)

#: Key and keystore suffixes.
_CREDENTIAL_SUFFIXES: tuple[str, ...] = (
    ".env",
    ".p8",
    ".ppk",
    ".pkcs12",
    ".ovpn",
    ".pem",
    ".key",
    ".p12",
    ".pfx",
    ".jks",
    ".keystore",
    ".kdbx",
    ".tfvars",
    ".tfvars.json",
    ".auto.tfvars",
    ".auto.tfvars.json",
    ".tfstate",
    ".tfstate.backup",
    ".pkrvars.hcl",
)

#: ``(directory, basename)`` pairs that are credentials only inside that directory.
_DIRECTORY_FILES: frozenset[tuple[str, str]] = frozenset(
    {
        (".cargo", "credentials.toml"),
        (".claude", ".credentials.json"),
        (".m2", "settings.xml"),
        (".azure", "accesstokens.json"),
        (".docker", "config.json"),
        (".aws", "credentials"),
        (".kube", "config"),
    }
)

#: Files in an ``.ssh`` directory that are public by design.
_SSH_PUBLIC_NAMES: frozenset[str] = frozenset({"known_hosts"})

#: Name prefixes of SSH private keys; a ``.pub`` name is the public half.
_PRIVATE_KEY_PREFIXES: tuple[str, ...] = ("id_rsa", "id_dsa", "id_ecdsa", "id_ed25519")

#: Name prefixes of downloaded JSON keys and OAuth clients (compared lower-case).
_JSON_KEY_PREFIXES: tuple[str, ...] = (
    "service-account",
    "service_account",
    "serviceaccountkey",
    "client_secret",
)

#: Data suffixes that make ``secrets[.<anything>].<suffix>`` a credential store.
_SECRETS_DATA_SUFFIXES: frozenset[str] = frozenset(
    {"yaml", "yml", "json", "toml", "ini", "properties", "env"}
)

#: Source and document extensions that keep a ``kubeconfig`` name ordinary code or docs.
_KUBECONFIG_SOURCE_TOKENS: frozenset[str] = frozenset(
    {
        "go",
        "py",
        "pyi",
        "ts",
        "tsx",
        "js",
        "jsx",
        "mjs",
        "cjs",
        "md",
        "mdx",
        "rst",
        "txt",
        "adoc",
        "rs",
        "rb",
        "java",
        "kt",
        "kts",
        "scala",
        "swift",
        "c",
        "h",
        "cc",
        "cpp",
        "cxx",
        "hpp",
        "hh",
        "cs",
        "php",
        "pl",
        "pm",
        "lua",
        "sh",
        "bash",
        "zsh",
        "fish",
        "ps1",
        "bat",
        "cmd",
        "sql",
        "html",
        "htm",
        "css",
        "scss",
        "sass",
        "less",
        "vue",
        "svelte",
        "xml",
    }
)


def _names_kubeconfig(name: str) -> bool:
    """Return whether *name* is a kubeconfig data file, not its source or docs."""
    if name.endswith((".pub", ".sample", ".template", ".example")):
        return False
    tokens = [token for token in re.split(r"[._-]+", name) if token]
    if "kubeconfig" not in tokens:
        return False
    return not any(token in _KUBECONFIG_SOURCE_TOKENS for token in tokens)


def _normalized(part: str) -> str:
    """Lower-case a name part and drop trailing spaces and dots.

    Some file systems drop them when a file is opened, so ``.netrc .`` is
    ``.netrc``; the name rules compare what is left.
    """
    return part.rstrip(" .").lower()


_CREDENTIAL_WORDS = frozenset(
    {
        "credential",
        "credentials",
        "creds",
        "secret",
        "secrets",
        "serviceaccount",
        "adminsdk",
        "apikey",
        "apikeys",
        "keystore",
        "passwd",
    }
)
_CREDENTIAL_PAIRS = frozenset({("service", "account"), ("oauth", "creds"), ("oauth", "token")})
_CREDENTIAL_DIRECTORIES = frozenset({"secrets", ".secrets", "credentials", ".credentials"})
_DATA_EXTENSIONS = frozenset(
    {"json", "yaml", "yml", "toml", "ini", "cfg", "conf", "env", "properties", "csv", "txt", "bak"}
)
_SAMPLE_WORDS = frozenset({"sample", "example", "template"})


# Common YAML source files for filters and playbooks. Only these complete
# basenames qualify, and never under a credential directory.
_MASKING_SOURCE_NAMES = frozenset({"mask_secrets.yml", "register_secret.yml", "secret_masking.yml"})
_SOURCE_EXTENSIONS = _KUBECONFIG_SOURCE_TOKENS - _DATA_EXTENSIONS


def _credential_pattern(path: PurePosixPath) -> bool:
    """Apply new name patterns only after all established store rules."""
    name = _normalized(path.name).casefold()
    suffix = PurePosixPath(name).suffix.removeprefix(".")
    words = [part for part in re.split(r"[._-]+", PurePosixPath(name).stem) if part]
    if (
        suffix in _SOURCE_EXTENSIONS
        or suffix in _SAMPLE_WORDS
        or not _SAMPLE_WORDS.isdisjoint(words)
    ):
        return False
    if any(_normalized(part).casefold() in _CREDENTIAL_DIRECTORIES for part in path.parts[:-1]):
        return True
    if name in _MASKING_SOURCE_NAMES or (suffix and suffix not in _DATA_EXTENSIONS):
        return False
    return not _CREDENTIAL_WORDS.isdisjoint(words) or any(
        pair in _CREDENTIAL_PAIRS for pair in itertools.pairwise(words)
    )


def _named_as_credential_store(path: PurePosixPath) -> bool:
    """Return whether the name alone marks *path* as a credential store."""
    name = _normalized(path.name)
    if name.startswith(".env") or name in _CREDENTIAL_NAMES:
        return True
    if name.endswith(_CREDENTIAL_SUFFIXES):
        return True
    if name.startswith(_PRIVATE_KEY_PREFIXES) and not name.endswith(".pub"):
        return True
    parent = _normalized(path.parent.name)
    if (parent, name) in _DIRECTORY_FILES:
        return True
    if ".ssh" in (_normalized(part) for part in path.parts[:-1]):
        return not name.endswith(".pub") and name not in _SSH_PUBLIC_NAMES
    if parent == "gh" and name == "hosts.yml" and _normalized(path.parent.parent.name) == ".config":
        return True
    if _names_kubeconfig(name):
        return True
    if name.startswith(_JSON_KEY_PREFIXES) and name.endswith(".json"):
        return True
    parts = name.split(".")
    if len(parts) > 1 and parts[0] == "secrets" and parts[-1] in _SECRETS_DATA_SUFFIXES:
        return True
    if name.startswith(_PRIVATE_KEY_PREFIXES) and name.endswith(".pub"):
        return False
    return _credential_pattern(path)


def is_credential_file(rel: str, *, root: Path) -> bool:
    """Return whether *rel* (relative to *root*) is a credential file.

    Args:
        rel (str): Repository-relative path as git lists it.
        root (Path): Directory *rel* is relative to.

    Returns:
        bool: ``True`` when *rel* names a credential file. The caller decides
        whether it is withheld (a file new to the comparison base is) and must
        not read a withheld file's bytes.
    """
    path = PurePosixPath(Path(rel).as_posix())
    if _named_as_credential_store(path):
        return True
    if "/".join(_normalized(part) for part in path.parts) == _LOCAL_CONFIG_REL:
        return True

    from mergecraft.config.env import LocalDotEnv, from_env

    configured = from_env(LocalDotEnv, os.environ).MERGECRAFT_ENV
    if not configured:
        return False
    try:
        return (root / rel).resolve() == Path(configured).resolve()
    except OSError:
        return False


def credential_patterns_markdown() -> str:
    """Render the local credential-name reference for the review guide."""

    def names(values: Iterable[str]) -> str:
        return " ".join(f"`{value}`" for value in sorted(values))

    return "\n".join(
        (
            "| Match | Names |",
            "|---|---|",
            f"| Exact names | {names(_CREDENTIAL_NAMES)} |",
            f"| Key, environment and state file endings | {names(_CREDENTIAL_SUFFIXES)} |",
            f"| Tool-specific paths | {names(f'{directory}/{file}' for directory, file in _DIRECTORY_FILES)} |",
            f"| Private key prefixes | {names(_PRIVATE_KEY_PREFIXES)} |",
            f"| JSON key prefixes | {names(_JSON_KEY_PREFIXES)} |",
            f"| `secrets.*` data suffixes | {names(_SECRETS_DATA_SUFFIXES)} |",
            f"| Directory components | {names(_CREDENTIAL_DIRECTORIES)} |",
            f"| Stem words | {names(_CREDENTIAL_WORDS)} |",
            f"| Adjacent words | {names(' '.join(pair) for pair in _CREDENTIAL_PAIRS)} |",
            f"| Stem rule extensions, also extensionless | {names(_DATA_EXTENSIONS)} |",
            f"| Sample words | {names(_SAMPLE_WORDS)} |",
            f"| Source and documentation extensions | {names(_SOURCE_EXTENSIONS)} |",
            f"| YAML source names outside credential directories | {names(_MASKING_SOURCE_NAMES)} |",
        )
    )


__all__ = ["credential_patterns_markdown", "is_credential_file"]
