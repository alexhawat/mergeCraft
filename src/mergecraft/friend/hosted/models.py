"""The contract models the host sends and the compute routes answer (spec §3.2).

Every model forbids unknown keys: a contract change cannot be half-understood.
The bounds are my-ci's own (my-ci ``localci/review_pipeline.py`` and
``localci/app.py``), or -- where the spec gives none -- this contract's.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, RootModel, field_validator

#: A my-ci slot's label, measured after stripping, 1-80 characters.
_LABEL_MAX = 80
#: A slot's model reference, at most 180 characters.
_MODEL_MAX = 180
#: A slot's credential *name*, at most 101 characters.
_CREDENTIAL_MAX = 101

#: ``provider/model`` as my-ci's pattern spells it.
MODEL_PATTERN = r"^[a-z0-9][a-z0-9_-]*/[A-Za-z0-9][A-Za-z0-9._:/-]*$"
#: ``NAME_API_KEY`` as my-ci's pattern spells it.
CREDENTIAL_PATTERN = r"^(?:[A-Z][A-Z0-9_]*_)?API_KEY$"
#: A secret's name as the contract spells it.
SECRET_NAME_PATTERN = r"^[A-Z][A-Z0-9_]{0,100}$"


class MyCiSettings(BaseModel):
    """my-ci's stored review fields for one repository (spec §3.2)."""

    model_config = ConfigDict(extra="forbid", strict=True)

    review: bool = Field(title="Run review on pull requests")
    failureThreshold: Literal["major", "minor", "trivial"] = Field(title="Failure threshold")
    ciRequiresReview: bool = Field(title="CI waits for the review")
    timeoutSeconds: int = Field(ge=60, le=3000, title="Review timeout (seconds)")
    tokenCeiling: int | None = Field(
        default=None, ge=1, le=100_000_000, title="Token ceiling (or none)"
    )
    publishWorkflowReview: bool = Field(title="Publish the workflow review")
    runBotPrs: bool = Field(title="Run on bot pull requests")


class MyCiSlot(BaseModel):
    """One model of a my-ci reviewer chain, with the key my-ci stores for it."""

    model_config = ConfigDict(extra="forbid")

    label: str = Field(min_length=1, max_length=_LABEL_MAX)
    model: str = Field(max_length=_MODEL_MAX, pattern=MODEL_PATTERN)
    credential: str = Field(max_length=_CREDENTIAL_MAX, pattern=CREDENTIAL_PATTERN)

    @field_validator("label", mode="before")
    @classmethod
    def _strip_label(cls, value: Any) -> Any:
        """Measure the label after stripping, as my-ci does."""
        return value.strip() if isinstance(value, str) else value


class MyCiPipeline(RootModel[list[list[MyCiSlot]]]):
    """An ordered list of at most 16 chains of 1-3 slots (contract 1)."""

    @field_validator("root")
    @classmethod
    def _bound_chains(cls, value: list[list[MyCiSlot]]) -> list[list[MyCiSlot]]:
        if len(value) > 16:
            msg = "a pipeline carries at most 16 chains"
            raise ValueError(msg)
        for chain in value:
            if not 1 <= len(chain) <= 3:
                msg = "a chain carries between 1 and 3 slots"
                raise ValueError(msg)
        return value


class AgentOrigin(RootModel[str]):
    """Where one agent of the effective config comes from."""

    @field_validator("root")
    @classmethod
    def _one_origin(cls, value: str) -> str:
        if value not in {"base", "my-ci", "fixed"}:
            msg = f"unknown origin {value!r}"
            raise ValueError(msg)
        return value


class Origins(BaseModel):
    """Where every agent and settings key of the effective config comes from."""

    model_config = ConfigDict(extra="forbid")

    agents: dict[str, AgentOrigin]
    keys: dict[str, AgentOrigin]


class FixedSetting(BaseModel):
    """One item my-ci forces, and why the editor shows it locked."""

    model_config = ConfigDict(extra="forbid")

    key: str
    value: Any
    reason: str


class Blocker(BaseModel):
    """One reason my-ci would block the next run."""

    model_config = ConfigDict(extra="forbid")

    code: str
    message: str = Field(max_length=2000)
    agent: str | None = None
    slot: int | None = None


class BaseRevision(BaseModel):
    """The base revision my-ci read the config from."""

    model_config = ConfigDict(extra="forbid")

    branch: str
    commit: str = Field(pattern=r"^[0-9a-f]{40}$")
    present: bool


class Effective(BaseModel):
    """The effective config my-ci computed, and where each part came from."""

    model_config = ConfigDict(extra="forbid")

    config: dict[str, Any]
    origins: Origins
    fixed: list[FixedSetting] = Field(default_factory=list, max_length=64)
    blockers: list[Blocker] = Field(default_factory=list, max_length=200)
    secretNames: list[str] = Field(default_factory=list, max_length=1000)
    base: BaseRevision

    @field_validator("secretNames")
    @classmethod
    def _secret_names(cls, value: list[str]) -> list[str]:
        import re

        pattern = re.compile(SECRET_NAME_PATTERN)
        for name in value:
            if pattern.fullmatch(name) is None:
                msg = f"invalid secret name {name!r}"
                raise ValueError(msg)
        return value


class BaseIssue(BaseModel):
    """One issue the base text already carries, in the laptop editor's shape."""

    model_config = ConfigDict(extra="forbid")

    severity: str
    code: str
    path: str
    message: str
    fix: Any = None


class CheckRequest(BaseModel):
    """The body of ``POST /api/hosted/check``."""

    model_config = ConfigDict(extra="forbid")

    configText: str | None


class EditRequest(BaseModel):
    """The body of ``POST /api/hosted/edit``."""

    model_config = ConfigDict(extra="forbid")

    configText: str | None
    operations: list[dict[str, Any]] = Field(default_factory=list, max_length=64)


class ViewRequest(BaseModel):
    """The body of ``POST /api/hosted/view``."""

    model_config = ConfigDict(extra="forbid")

    effective: Effective
    settings: MyCiSettings
    pipeline: MyCiPipeline
    baseIssues: list[BaseIssue] = Field(default_factory=list, max_length=1000)


class RouteRequest(BaseModel):
    """The body of ``POST /api/hosted/route``."""

    model_config = ConfigDict(extra="forbid")

    operations: list[dict[str, Any]] = Field(default_factory=list, max_length=256)
    origins: Origins


class StageSchemaRequest(BaseModel):
    """The body of ``POST /api/hosted/stages/schema``."""

    model_config = ConfigDict(extra="forbid")

    id: str


class StageRenderRequest(BaseModel):
    """The body of ``POST /api/hosted/stages/render``."""

    model_config = ConfigDict(extra="forbid")

    value: Any
    stage: str | None = None


class StageParseRequest(BaseModel):
    """The body of ``POST /api/hosted/stages/parse``."""

    model_config = ConfigDict(extra="forbid")

    text: str
    stage: str | None = None


__all__ = [
    "AgentOrigin",
    "BaseIssue",
    "BaseRevision",
    "Blocker",
    "CheckRequest",
    "EditRequest",
    "Effective",
    "FixedSetting",
    "MyCiPipeline",
    "MyCiSettings",
    "MyCiSlot",
    "Origins",
    "RouteRequest",
    "StageParseRequest",
    "StageRenderRequest",
    "StageSchemaRequest",
    "ViewRequest",
]
