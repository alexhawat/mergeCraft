"""The contract models the host sends and the compute routes answer (spec §3.2).

Every model forbids unknown keys: a contract change cannot be half-understood.
The bounds are my-ci's own (my-ci ``localci/review_pipeline.py`` and
``localci/app.py``), or -- where the spec gives none -- this contract's.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal, LiteralString

from pydantic import BaseModel, ConfigDict, Field, RootModel, field_validator, model_validator

from mergecraft.config.agent_roster import AGENT_NAME_PATTERN

#: A my-ci slot's label, measured after stripping, 1-80 characters.
_LABEL_MAX = 80
#: A slot's model reference, at most 180 characters.
_MODEL_MAX = 180
#: A slot's credential *name*, at most 101 characters.
_CREDENTIAL_MAX = 101

#: The most reviewers one pipeline carries.
MAX_REVIEWERS = 16
#: The most models one reviewer chain carries.
MAX_CHAIN_SLOTS = 3
#: The shortest and longest secondary-reviewer timeout, from the roster.
TIMEOUT_MIN_S = 60
TIMEOUT_MAX_S = 900
#: The longest lens id a reviewer names.
MAX_LENS_CHARS = 80
#: The longest agent name, as the roster pattern spells it.
MAX_NAME_CHARS = 32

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


class MyCiReviewer(BaseModel):
    """One reviewer of a contract 2 pipeline (spec §9).

    The bounds are mergeCraft's roster's, so every stored pipeline is a valid
    roster: an optional agent name of at most 32 characters, one earlier reviewer
    to run after (or none), a lens id or none, a ``required`` flag and a timeout
    of 60-900 seconds or the default.
    """

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, pattern=AGENT_NAME_PATTERN, max_length=MAX_NAME_CHARS)
    label: str = Field(min_length=1, max_length=_LABEL_MAX)
    after: str | None = Field(default=None, max_length=MAX_NAME_CHARS)
    lens: str | None = Field(default=None, max_length=MAX_LENS_CHARS)
    required: bool = True
    timeoutSeconds: int | None = Field(default=None, ge=TIMEOUT_MIN_S, le=TIMEOUT_MAX_S)
    chain: list[MyCiSlot] = Field(min_length=1, max_length=MAX_CHAIN_SLOTS)

    @field_validator("label", mode="before")
    @classmethod
    def _strip_label(cls, value: Any) -> Any:
        """Measure the label after stripping, as my-ci does."""
        return value.strip() if isinstance(value, str) else value


class MyCiPipeline(RootModel[list[MyCiReviewer] | list[list[MyCiSlot]]]):
    """A my-ci pipeline in either shape (spec §9).

    A list of lists of slots is contract 1's shape: the reviewers run in
    sequence. A list of reviewer objects is contract 2's: a reviewer names one
    earlier reviewer to run after, or nothing to run in parallel with the other
    level 0 reviewers.
    """

    @model_validator(mode="after")
    def _bound_and_check(self) -> MyCiPipeline:
        root = self.root
        if not root:
            return self
        if len(root) > MAX_REVIEWERS:
            msg = f"a pipeline carries at most {MAX_REVIEWERS} reviewers"
            raise ValueError(msg)
        reviewers = [item for item in root if isinstance(item, MyCiReviewer)]
        if len(reviewers) == len(root):
            names = [
                reviewer.name if reviewer.name is not None else positional_name(index)
                for index, reviewer in enumerate(reviewers)
            ]
            if len(set(names)) != len(names):
                msg = "reviewer names must be unique"
                raise ValueError(msg)
            seen: set[str] = set()
            for name, reviewer in zip(names, reviewers, strict=True):
                if reviewer.after is not None and reviewer.after not in seen:
                    msg = f"after must name an earlier reviewer, got {reviewer.after!r}"
                    raise ValueError(msg)
                seen.add(name)
            return self
        chains = [item for item in root if isinstance(item, list)]
        if len(chains) == len(root):
            for chain in chains:
                if not 1 <= len(chain) <= MAX_CHAIN_SLOTS:
                    msg = f"a chain carries between 1 and {MAX_CHAIN_SLOTS} slots"
                    raise ValueError(msg)
            return self
        msg = "a pipeline is all reviewers or all chains, never both"
        raise ValueError(msg)


def positional_name(index: int) -> str:
    """Return the name my-ci gives the reviewer at *index*."""
    return "reviewer" if index == 0 else f"reviewer-{index + 1}"


def to_v2(pipeline: MyCiPipeline | list[Any]) -> list[MyCiReviewer]:
    """Return *pipeline* as reviewers, filling names and the shape 1 defaults.

    Chain *i* of a shape 1 pipeline becomes the reviewer my-ci names at position
    *i*, running after the previous one, with the first slot's label, no lens,
    ``required`` true and the default timeout. A shape 2 pipeline is only filled
    in. Nothing else changes, so the call is total and idempotent.
    """
    root: list[Any] = list(pipeline.root) if isinstance(pipeline, MyCiPipeline) else list(pipeline)
    reviewers: list[MyCiReviewer] = []
    for index, item in enumerate(root):
        if isinstance(item, (Mapping, MyCiReviewer)):
            reviewer = item if isinstance(item, MyCiReviewer) else MyCiReviewer.model_validate(item)
            reviewers.append(
                reviewer.model_copy(update={"name": reviewer.name or positional_name(index)})
            )
            continue
        chain = [
            slot if isinstance(slot, MyCiSlot) else MyCiSlot.model_validate(slot) for slot in item
        ]
        reviewers.append(
            MyCiReviewer(
                name=positional_name(index),
                label=chain[0].label,
                after=positional_name(index - 1) if index else None,
                lens=None,
                required=True,
                timeoutSeconds=None,
                chain=chain,
            )
        )
    return reviewers


class ContractOneError(ValueError):
    """Raised when a pipeline cannot be expressed in contract 1's shape."""

    def __init__(self, reviewer_name: str, reason: LiteralString) -> None:
        super().__init__(f"{reviewer_name} {reason}")
        self.reviewer_name = reviewer_name
        self.reason = reason


def to_v1(pipeline: MyCiPipeline | list[Any]) -> list[list[dict[str, Any]]]:
    """Return *pipeline* as contract 1 chains, or raise :class:`ContractOneError`.

    Contract 1 carries a list of chains and nothing else: every reviewer runs
    after the one before it, with no lens, no timeout and ``required`` true.
    A pipeline that carries any other reviewer option is refused rather than
    written to a contract 1 my-ci, which would silently drop what it cannot
    store.
    """
    reviewers = to_v2(pipeline)
    for index, reviewer in enumerate(reviewers):
        reviewer_name = reviewer.name or positional_name(index)
        expected_after = positional_name(index - 1) if index else None
        if reviewer.lens is not None:
            raise ContractOneError(reviewer_name, "carries a lens")
        if reviewer.timeoutSeconds is not None:
            raise ContractOneError(reviewer_name, "carries a timeout")
        if reviewer.required is not True:
            raise ContractOneError(reviewer_name, "is not required")
        if reviewer.after != expected_after:
            raise ContractOneError(reviewer_name, "does not run after the reviewer before it")
    return [[slot.model_dump(mode="json") for slot in reviewer.chain] for reviewer in reviewers]


#: Where an item of the effective config comes from.
AgentOrigin = Literal["base", "my-ci", "fixed"]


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


def _bounded_items(value: list[str], limit: int) -> list[str]:
    for item in value:
        if len(item) > limit:
            msg = f"an item is at most {limit} characters"
            raise ValueError(msg)
    return value


class Pull(BaseModel):
    """What my-ci stores about the pull request a preview or plan is about.

    my-ci stores no list of changed paths, so ``paths`` is empty and the plan is
    not narrowed by path; the shape is the spec's so the field stays usable when
    my-ci starts storing one.
    """

    model_config = ConfigDict(extra="forbid")

    author: str = Field(max_length=200)
    labels: list[str] = Field(default_factory=list, max_length=100)
    paths: list[str] = Field(default_factory=list, max_length=5000)
    bot: bool = False

    @field_validator("labels")
    @classmethod
    def _bound_labels(cls, value: list[str]) -> list[str]:
        return _bounded_items(value, 200)

    @field_validator("paths")
    @classmethod
    def _bound_paths(cls, value: list[str]) -> list[str]:
        return _bounded_items(value, 500)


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


class PlanRequest(BaseModel):
    """The body of ``POST /api/hosted/plan``."""

    model_config = ConfigDict(extra="forbid")

    effective: Effective
    pull: Pull


class CatalogRequest(BaseModel):
    """The body of ``POST /api/hosted/catalog``."""

    model_config = ConfigDict(extra="forbid")

    configText: str | None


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
    "MAX_CHAIN_SLOTS",
    "MAX_LENS_CHARS",
    "MAX_NAME_CHARS",
    "MAX_REVIEWERS",
    "TIMEOUT_MAX_S",
    "TIMEOUT_MIN_S",
    "AgentOrigin",
    "BaseIssue",
    "BaseRevision",
    "Blocker",
    "CatalogRequest",
    "CheckRequest",
    "ContractOneError",
    "EditRequest",
    "Effective",
    "FixedSetting",
    "MyCiPipeline",
    "MyCiReviewer",
    "MyCiSettings",
    "MyCiSlot",
    "Origins",
    "PlanRequest",
    "Pull",
    "RouteRequest",
    "StageParseRequest",
    "StageRenderRequest",
    "StageSchemaRequest",
    "ViewRequest",
    "positional_name",
    "to_v1",
    "to_v2",
]
