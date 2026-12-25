"""Policy exceptions — bounded waivers with expiry (DG5)."""

from __future__ import annotations

from datetime import UTC, datetime

import yaml
from loguru import logger
from pydantic import BaseModel, ConfigDict, ValidationError, field_validator

from mergecraft.config.yaml_unique import safe_load_bounded
from mergecraft.policy.schema import (
    PolicyConfigError,
    _raise_config_error,
    scope_uses_directory_spelling,
)
from mergecraft.policy.scoping import ScopeContext, _scope_fields_match


class ExceptionScope(BaseModel):
    """Scope restriction for a policy exception waiver."""

    model_config = ConfigDict(extra="forbid")

    org: str | None = None
    repo: str | None = None
    branch: str | None = None
    path: str | None = None
    language: str | None = None

    @field_validator("path")
    @classmethod
    def _warn_about_a_directory_spelling(cls, value: str | None) -> str | None:
        """Name a waiver path written with a leading ``/`` or a trailing ``/``.

        A waiver is never normalised: widening one would relax the gate. Such a
        path matches nothing, so the run log names it while it is still ignored.
        """
        if value and scope_uses_directory_spelling(value):
            logger.warning(
                "policy: waiver scope.path {!r} starts or ends with '/', which matches "
                "nothing; write the plain repo-relative form (for example 'infra/**')",
                value,
            )
        return value


class PolicyException(BaseModel):
    """A time-bounded waiver for one policy rule."""

    model_config = ConfigDict(extra="forbid")

    id: str
    rule_id: str
    reason: str
    approver: str
    scope: ExceptionScope
    expires_at: datetime


def parse_exception(text: str) -> PolicyException:
    """Parse one YAML exception document."""
    try:
        loaded = safe_load_bounded(text)
    except yaml.YAMLError as exc:
        msg = f"invalid YAML in policy exception: {exc}"
        raise PolicyConfigError(msg) from exc
    if not isinstance(loaded, dict):
        msg = "policy exception must be a YAML mapping"
        raise PolicyConfigError(msg)
    try:
        return PolicyException.model_validate(loaded)
    except ValidationError as exc:
        _raise_config_error(exc, document_kind="policy exception")


def parse_exceptions_document(text: str) -> list[PolicyException]:
    """Parse a policy exceptions bundle (``exceptions:`` list) or one document."""
    try:
        loaded = safe_load_bounded(text)
    except yaml.YAMLError as exc:
        msg = f"invalid YAML in policy exceptions document: {exc}"
        raise PolicyConfigError(msg) from exc
    if loaded is None:
        msg = "policy exceptions document is empty"
        raise PolicyConfigError(msg)
    if isinstance(loaded, dict) and "exceptions" in loaded:
        exceptions_raw = loaded["exceptions"]
        if not isinstance(exceptions_raw, list):
            msg = "policy 'exceptions' key must be a list"
            raise PolicyConfigError(msg)
        parsed: list[PolicyException] = []
        for item in exceptions_raw:
            if not isinstance(item, dict):
                msg = "each policy exception must be a YAML mapping"
                raise PolicyConfigError(msg)
            try:
                parsed.append(PolicyException.model_validate(item))
            except ValidationError as exc:
                _raise_config_error(exc, document_kind="policy exception")
        return parsed
    return [parse_exception(text)]


def exception_applies(
    exc: PolicyException,
    *,
    context: ScopeContext,
    now: datetime,
) -> bool:
    """Return whether ``exc`` is active for ``context`` at ``now``."""
    expires = exc.expires_at
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=UTC)
    current = now if now.tzinfo is not None else now.replace(tzinfo=UTC)
    if current >= expires:
        return False
    # The waiver's fields are compared exactly as written: it never goes through
    # ``RuleScope``'s directory-spelling normalisation, because widening a waiver
    # would relax the gate. ``ExceptionScope`` names a misspelled path in the log.
    return _scope_fields_match(
        org=exc.scope.org,
        repo=exc.scope.repo,
        branch=exc.scope.branch,
        path=exc.scope.path,
        language=exc.scope.language,
        symbol=None,
        context=context,
    )


__all__ = [
    "ExceptionScope",
    "PolicyException",
    "exception_applies",
    "parse_exception",
    "parse_exceptions_document",
]
