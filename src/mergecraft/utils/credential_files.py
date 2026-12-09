"""Which paths are credential files, never review input (§C1; D1).

A local review builds its diff from the operator's checkout, and the diff is
sent to the provider. A credential store that is new to the checkout must not
enter that diff. This module is the single definition of "credential file" for
that exclusion, so every review mode agrees.

The rules, one table:

* the basename matches ``.env*`` at any depth (``.env``, ``.env.local``,
  ``.envrc``, and, fail closed, ``.env.example``);
* the basename is a known credential store (``.netrc``, ``.npmrc``,
  ``.pypirc``, ``.git-credentials``, ``id_rsa``, ``credentials.json``, ...);
* the basename ends in a key or keystore suffix (``.pem``, ``.key``, ``.p12``,
  ``.pfx``, ``.jks``, ``.keystore``, ``.kdbx``);
* the file is a credential only inside its tool's directory
  (``.docker/config.json``, ``.aws/credentials``, ``.kube/config``, and any
  ``.ssh`` file except public keys and ``known_hosts``);
* the basename matches ``service-account*.json`` or ``secrets.<data suffix>``;
* the path is ``.mergecraft/config.local.yaml``, the local settings overlay that
  holds provider and model overrides;
* the path resolves to the same file ``MERGECRAFT_ENV`` names.

Names are compared case-insensitively. Whether a matching file is withheld also
depends on its history: the diff assembly withholds it only when it is new
relative to the comparison base (see :mod:`mergecraft.utils.offline_diff`).
"""

from __future__ import annotations

import os
from pathlib import Path, PurePosixPath

_LOCAL_CONFIG_REL = ".mergecraft/config.local.yaml"

#: Basenames that are credential stores wherever they live.
_CREDENTIAL_NAMES: frozenset[str] = frozenset(
    {
        ".netrc",
        "_netrc",
        ".npmrc",
        ".yarnrc.yml",
        ".pypirc",
        ".git-credentials",
        ".pgpass",
        ".my.cnf",
        ".dockercfg",
        ".envrc",
        ".dev.vars",
        "credentials.json",
        "id_rsa",
        "id_dsa",
        "id_ecdsa",
        "id_ed25519",
    }
)

#: Key and keystore suffixes.
_CREDENTIAL_SUFFIXES: tuple[str, ...] = (
    ".pem",
    ".key",
    ".p12",
    ".pfx",
    ".jks",
    ".keystore",
    ".kdbx",
)

#: ``(directory, basename)`` pairs that are credentials only inside that directory.
_DIRECTORY_FILES: frozenset[tuple[str, str]] = frozenset(
    {
        (".docker", "config.json"),
        (".aws", "credentials"),
        (".kube", "config"),
    }
)

#: Files in an ``.ssh`` directory that are public by design.
_SSH_PUBLIC_NAMES: frozenset[str] = frozenset({"known_hosts"})

#: Data suffixes that make ``secrets.<suffix>`` a credential store.
_SECRETS_DATA_SUFFIXES: frozenset[str] = frozenset({"yaml", "yml", "json", "toml", "env"})


def _named_as_credential_store(path: PurePosixPath) -> bool:
    """Return whether the name alone marks *path* as a credential store."""
    name = path.name.lower()
    if name.startswith(".env") or name in _CREDENTIAL_NAMES:
        return True
    if name.endswith(_CREDENTIAL_SUFFIXES):
        return True
    parent = path.parent.name.lower()
    if (parent, name) in _DIRECTORY_FILES:
        return True
    if ".ssh" in (part.lower() for part in path.parts[:-1]):
        return not name.endswith(".pub") and name not in _SSH_PUBLIC_NAMES
    if name.startswith("service-account") and name.endswith(".json"):
        return True
    stem, dot, suffix = name.partition(".")
    return stem == "secrets" and bool(dot) and suffix in _SECRETS_DATA_SUFFIXES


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
    if path.as_posix() == _LOCAL_CONFIG_REL:
        return True

    from mergecraft.config.env import LocalDotEnv, from_env

    configured = from_env(LocalDotEnv, os.environ).MERGECRAFT_ENV
    if not configured:
        return False
    try:
        return (root / rel).resolve() == Path(configured).resolve()
    except OSError:
        return False


__all__ = ["is_credential_file"]
