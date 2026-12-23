"""Batch GE — Hermes skill env vars (#415).

Pins D11: Hermes ``required_environment_variables`` in ``skills/harnesses.yaml``
and the generated Hermes package must name secrets mergeCraft actually reads — ``GEMINI_API_KEY`` (not ``GOOGLE_API_KEY``) as documented in
``docs/authentication.md``. ``NOUS_API_KEY`` left the list with the built-in
Nous provider.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

import pytest
import yaml

from tests.ci.workflow_support import REPO_ROOT
from tests.docs.support import load_harness_manifest, load_script_module

_GEN_PACKAGES = REPO_ROOT / "scripts" / "gen_agent_packages.py"
AUTH_DOC = REPO_ROOT / "docs" / "authentication.md"

_HERMES_ID = "hermes"
_GEMINI_ENV = "GEMINI_API_KEY"
_FORBIDDEN_GOOGLE_ENV = "GOOGLE_API_KEY"
_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---", re.DOTALL)
_ENV_VAR_RE = re.compile(r"`([A-Z][A-Z0-9_]+)`")


def _hermes_harness_row(manifest: dict[str, Any]) -> dict[str, Any]:
    for row in manifest.get("harnesses") or []:
        if isinstance(row, dict) and row.get("id") == _HERMES_ID:
            return row
    msg = "skills/harnesses.yaml missing harness id: hermes"
    raise AssertionError(msg)


def _coerce_env_var_list(raw: object, *, label: str) -> list[str]:
    assert isinstance(raw, list), f"{label} must declare required_environment_variables as a list"
    env_vars = [item for item in raw if isinstance(item, str)]
    assert len(env_vars) == len(raw), (
        f"{label} required_environment_variables entries must be strings"
    )
    return env_vars


def _required_env_vars_from_manifest() -> list[str]:
    row = _hermes_harness_row(load_harness_manifest())
    return _coerce_env_var_list(
        row.get("required_environment_variables"),
        label="Hermes harness",
    )


def _required_env_vars_from_skill_md() -> list[str]:
    module = load_script_module(_GEN_PACKAGES)
    rendered = module.render_all()
    assert "hermes" in rendered, "gen_agent_packages.py must render the Hermes package"
    text = rendered["hermes"]
    match = _FRONTMATTER_RE.match(text)
    assert match, "the generated Hermes package must declare YAML frontmatter (D11)"
    frontmatter = yaml.safe_load(match.group(1))
    assert isinstance(frontmatter, dict), "Hermes SKILL.md frontmatter must be a mapping"
    return _coerce_env_var_list(
        frontmatter.get("required_environment_variables"),
        label="generated Hermes package",
    )


def _auth_doc_table_rows() -> list[list[str]]:
    rows: list[list[str]] = []
    in_table = False
    for line in AUTH_DOC.read_text(encoding="utf-8").splitlines():
        if not line.strip().startswith("|"):
            if in_table:
                break
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) < 2 or set(cells[0]) <= {"-", ":"}:
            continue
        if cells[0].lower() == "provider":
            in_table = True
            rows = [cells]
            continue
        if in_table:
            rows.append(cells)
    return rows


def _auth_doc_env_names_for_provider(provider_label: str) -> set[str]:
    rows = _auth_doc_table_rows()
    assert rows, "docs/authentication.md provider table missing (D11)"
    for row in rows[1:]:
        if provider_label.lower() in row[0].lower():
            return {match.group(1) for match in _ENV_VAR_RE.finditer(" ".join(row))}
    msg = f"docs/authentication.md missing provider row for {provider_label!r}"
    raise AssertionError(msg)


_ENV_GETTERS: dict[str, Callable[[], list[str]]] = {
    "manifest": _required_env_vars_from_manifest,
    "skill_md": _required_env_vars_from_skill_md,
}


@pytest.mark.parametrize("source", _ENV_GETTERS.keys())
@pytest.mark.parametrize(
    ("env_name", "must_present"),
    [
        (_GEMINI_ENV, True),
        (_FORBIDDEN_GOOGLE_ENV, False),
    ],
)
def test_hermes_required_env_var(
    source: str,
    env_name: str,
    must_present: bool,
) -> None:
    """Hermes manifest and generated SKILL.md must agree on auth env var names."""
    env_vars = _ENV_GETTERS[source]()
    if must_present:
        detail = (
            f"{source} required_environment_variables must include {env_name} "
            "per docs/authentication.md"
        )
    else:
        detail = f"{source} must not list {env_name}; use {_GEMINI_ENV} per docs/authentication.md"
    assert (env_name in env_vars) == must_present, detail


def test_hermes_env_names_match_authentication_doc() -> None:
    """Hermes manifest and SKILL.md env vars must include the auth-doc Gemini name."""
    gemini_envs = _auth_doc_env_names_for_provider("Google")
    assert _GEMINI_ENV in gemini_envs, "docs/authentication.md must document GEMINI_API_KEY"
    getter_items = list(_ENV_GETTERS.items())
    assert getter_items
    for source, getter in getter_items:
        env_vars = set(getter())
        assert _GEMINI_ENV in env_vars, (
            f"Hermes {source} required_environment_variables missing {_GEMINI_ENV}"
        )
        assert _FORBIDDEN_GOOGLE_ENV not in env_vars
