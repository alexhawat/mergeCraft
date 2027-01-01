"""Frozen campaign cases and the manifest that pins them.

Module: mergecraft.evals.campaign
Depends: pydantic

Exports:
    Constants:
        MAX_LINE_SLACK — Widest line slack a manifest may declare.
        MAX_ATTEMPTS_PER_CASE — Most attempts per case and run a manifest may allow.
        MIN_SAMPLE_POPULATION — Fewest candidates a sample may be drawn from.
        MAX_SAMPLE_FRACTION — Largest share of its population a sample may draw.
        EXCLUSION_REASONS — The words an exclusion reason may start with.
    Classes:
        CampaignCaseProvenance — Where a case came from and why it was selected.
        CampaignCase — One patch-bearing campaign case.
        CampaignSample — One recorded draw: seed, population, size, exclusions.
        CampaignAttemptEvent — One line of the campaign's attempt log.
        BenchmarkCampaignManifest — Frozen inputs and budget for one campaign.
    Functions:
        population_sha256 — The canonical hash of a sample population.
        sample_seed — The seed a campaign's draw takes, derived from fixed data.
        case_draw_error — Why the manifest's cases are not its recorded draws.
        max_exclusions — How many drawn candidates a sample may exclude.
        exclusion_reason_code — The vocabulary word an exclusion reason starts with.
        append_attempt_event — Append one event to the attempt log, durably.
        read_attempt_log — Parse the attempt log.
        attempt_history — Group the log into attempts per run and case.
        discarded_attempts — Attempts per model that were not kept.
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import re
from collections import Counter
from datetime import datetime  # noqa: TC003 — pydantic reads the annotation at runtime
from pathlib import Path
from typing import Literal, Self

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
)

from mergecraft.evals.scoring import DEFAULT_LINE_SLACK

_SHA256_PATTERN = r"^[0-9a-f]{64}$"
_COMMIT_PATTERN = r"^[0-9a-f]{40}$"
_SAFE_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\Z")
_SAFE_REPO_RE = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\Z")

#: Per-case languages a campaign records so the results page can show coverage.
LANGUAGES: frozenset[str] = frozenset(
    {
        "Python",
        "JavaScript",
        "TypeScript",
        "Go",
        "Rust",
        "Ruby",
        "Java",
        "Kotlin",
        "C",
        "C++",
        "Other",
    }
)

# D3's permissive-licence allow-list. Patches and pre-patch context are
# redistributed with the campaign, so a copyleft case is excluded by policy.
ALLOWED_CASE_LICENCES: frozenset[str] = frozenset(
    {"MIT", "Apache-2.0", "BSD-2-Clause", "BSD-3-Clause", "ISC", "MPL-2.0"}
)


#: Widest line slack a manifest may declare in place of ``DEFAULT_LINE_SLACK``.
#: The slack lets a finding anchored on the statement next to a one-line defect
#: still count as finding it. Five lines keeps a match inside the defect's own
#: few statements; a wider window starts to credit a finding about a different
#: statement (or function) with the defect, which inflates precision and recall.
MAX_LINE_SLACK = 5


class CampaignCaseProvenance(BaseModel):
    """Where one campaign case came from and why it was selected.

    The frozen before-running record: a case without a pinned pull request,
    an allowed licence, a sampling slot and (for a defect) the fixing commit is
    not a campaign case.
    """

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    source_repo: str
    pull_url: str
    base_sha: str = Field(pattern=_COMMIT_PATTERN)
    head_sha: str = Field(pattern=_COMMIT_PATTERN)
    fix_commit_url: str | None = None
    licence_spdx: str
    licence_url: str
    selected_by: str
    case_class: Literal["clean", "defective"] = Field(alias="class")
    language: str | None = None
    excluded_reason: str | None = None

    @model_validator(mode="after")
    def _complete_provenance(self) -> Self:
        if _SAFE_REPO_RE.fullmatch(self.source_repo) is None:
            raise ValueError("provenance source_repo must be one owner/name pair")
        expected_pull = f"https://github.com/{self.source_repo}/pull/"
        number = self.pull_url.removeprefix(expected_pull)
        if not self.pull_url.startswith(expected_pull) or not number.isdigit():
            raise ValueError(
                "provenance pull_url must be a pinned https://github.com/<owner>/<repo>/pull/<n> URL"
            )
        if self.licence_spdx not in ALLOWED_CASE_LICENCES:
            raise ValueError(
                f"provenance licence {self.licence_spdx!r} is outside the permissive allow-list"
            )
        if not self.licence_url.startswith(f"https://github.com/{self.source_repo}/"):
            raise ValueError("provenance licence_url must live in the source repository")
        if not self.selected_by.startswith("sample:"):
            raise ValueError("provenance selected_by must name a recorded sample slot")
        if self.case_class == "defective" and not self.fix_commit_url:
            raise ValueError("provenance fix_commit_url is required for a defective case")
        if self.case_class == "clean" and self.fix_commit_url:
            raise ValueError("provenance fix_commit_url is only valid for a defective case")
        if self.fix_commit_url is not None and not re.fullmatch(
            rf"https://github\.com/{re.escape(self.source_repo)}/commit/[0-9a-f]{{40}}",
            self.fix_commit_url,
        ):
            raise ValueError(
                "provenance fix_commit_url must pin a full commit in the source repository"
            )
        if self.language is not None and self.language not in LANGUAGES:
            raise ValueError(f"provenance language {self.language!r} is not a known language")
        return self


#: Most review attempts of one case in one run a manifest may allow. One attempt,
#: one re-run after an outage and one more cover an operator's real failures; a
#: higher ceiling lets a case be re-rolled until its review suits, and every
#: discarded attempt is still reported per provider.
MAX_ATTEMPTS_PER_CASE = 3

#: Fewest candidates a recorded sample may be drawn from. The release bar needs
#: 30 cases of each class, so a draw of at most half its population needs 60.
MIN_SAMPLE_POPULATION = 60
#: Largest share of its population a sample may draw: a draw of the whole
#: population (or most of it) is the operator's list, not a random sample.
MAX_SAMPLE_FRACTION = 0.5

#: Why a drawn candidate may be left out, as the first word of its reason; free
#: text may follow after ``": "``. Anything else is choosing, not excluding.
EXCLUSION_REASONS: tuple[str, ...] = (
    "unavailable",
    "not-a-pull-request",
    "duplicate",
    "labelling-impossible",
)


def max_exclusions(size: int) -> int:
    """How many drawn candidates a sample of ``size`` may exclude: a tenth, at least one."""
    return max(1, size // 10)


def exclusion_reason_code(reason: str) -> str | None:
    """The vocabulary word an exclusion reason starts with, else ``None``."""
    code, separator, text = reason.strip().partition(":")
    if code not in EXCLUSION_REASONS or (separator and not text.strip()):
        return None
    return code


#: ``sample:<seed>:<population-sha256>:<n>`` — the one form a recorded draw takes.
SAMPLE_SELECTOR_RE = re.compile(
    r"sample:(?P<seed>-?[0-9]+):(?P<population>[0-9a-f]{64}):(?P<size>[0-9]+)\Z"
)


def population_sha256(population: list[str]) -> str:
    """Return the SHA-256 of the sorted population as compact JSON."""
    text = json.dumps(sorted(population), separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sample_seed(population: list[str], campaign_id: str) -> int:
    """The seed of a campaign's draw from ``population``, fixed before the draw.

    ``int(sha256(f"{population_sha256(population)}:{campaign_id}")[:16], 16)``:
    the seed follows from the population and the campaign id, both recorded
    before anything is drawn, so it cannot be tried until the draw suits.
    """
    text = f"{population_sha256(population)}:{campaign_id}"
    return int(hashlib.sha256(text.encode("utf-8")).hexdigest()[:16], 16)


class CampaignSample(BaseModel):
    """One recorded draw of campaign cases from a population of pull requests.

    The seed is ``sample_seed(population, campaign_id)``; the cases are
    ``random.Random(seed).sample(sorted(population), size)``,
    identified by their pull-request URL, minus the drawn candidates listed in
    ``excluded``: at most ``max_exclusions(size)`` of them, each with a reason
    that starts with one of ``EXCLUSION_REASONS``.
    """

    model_config = ConfigDict(extra="forbid")

    seed: int
    population: list[str] = Field(min_length=1)
    size: int = Field(gt=0)
    excluded: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _valid_draw(self) -> Self:
        if len(set(self.population)) != len(self.population):
            raise ValueError("a sample population must not repeat a candidate")
        if self.size > len(self.population):
            raise ValueError("a sample cannot draw more candidates than its population holds")
        return self

    @property
    def selector(self) -> str:
        """The ``selected_by`` value every case of this draw carries."""
        return f"sample:{self.seed}:{population_sha256(self.population)}:{self.size}"

    def draw(self) -> list[str]:
        """Re-draw the sample with the documented algorithm."""
        return random.Random(self.seed).sample(sorted(self.population), self.size)


class CampaignCase(BaseModel):
    """One independently adjudicated patch-bearing case."""

    model_config = ConfigDict(extra="forbid")

    case_id: str
    patch_path: str
    patch_sha256: str = Field(pattern=_SHA256_PATTERN)
    baseline_path: str
    baseline_sha256: str = Field(pattern=_SHA256_PATTERN)
    closed_world: bool
    label_status: Literal["independently_adjudicated", "jointly_adjudicated", "unanimous"]
    provenance: CampaignCaseProvenance

    @model_validator(mode="after")
    def _paths_are_relative(self) -> Self:
        for value in (self.patch_path, self.baseline_path):
            path = Path(value)
            if path.is_absolute() or ".." in path.parts:
                raise ValueError("campaign artifact paths must be confined relative paths")
        if not self.case_id.strip():
            raise ValueError("case_id must not be empty")
        return self


OPERATOR_CUSTODY_DISCLOSURE = (
    "The operator controlled the private campaign files, the labelling server or both, and "
    "was also one of the two raters. Until the labels were settled, the rules forbid the "
    "operator to read those files, or the other rater's answers outside the review screens. "
    "Nobody independent checked this."
)


class BenchmarkCampaignManifest(BaseModel):
    """Frozen operator-owned inputs and budget for one no-retry campaign."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.0.0"]
    synthetic: bool = False
    campaign_id: str
    corpus_commit: str = Field(pattern=_COMMIT_PATTERN)
    cases: list[CampaignCase]
    detection_label_receipt_path: str
    detection_label_receipt_sha256: str = Field(pattern=_SHA256_PATTERN)
    # How the campaign is scored (D6): the deterministic location scorer on
    # closed-world, two-rater labels by default, or a calibrated model judge.
    # The judge-calibration receipt is required only for "judge".
    scoring: Literal["location", "judge"] = "location"
    judge_calibration_receipt_path: str | None = None
    judge_calibration_receipt_sha256: str | None = Field(default=None, pattern=_SHA256_PATTERN)
    models: list[str]
    model_pins: dict[str, str]
    # Models whose provider publishes no versioned identifier. Their pin names
    # what was requested, not a fixed build, and every report has to say so.
    unversioned_models: list[str] = Field(default_factory=list)
    # True when the operator was also one of the two raters and kept the private
    # campaign files or ran the labelling server. Every report has to say so.
    operator_custody: bool = False
    per_review_timeout_seconds: int = Field(gt=0)
    per_review_token_limit: int = Field(gt=0)
    per_review_cost_budget_usd: float = Field(gt=0.0, allow_inf_nan=False)
    retry_limit: Literal[0]
    expected_case_count: int = Field(gt=0)
    total_campaign_spend_ceiling_usd: float = Field(gt=0.0, allow_inf_nan=False)
    # The draws the cases come from, and how often one case may be attempted
    # per run; the release gate refuses a manifest without either.
    samples: list[CampaignSample] = Field(default_factory=list)
    max_attempts_per_case: int | None = Field(default=None, gt=0)
    # The line slack every run scores with. Unset means ``DEFAULT_LINE_SLACK``;
    # a declared value may not exceed ``MAX_LINE_SLACK``.
    line_slack: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _validate_campaign(self) -> Self:
        if (
            self.max_attempts_per_case is not None
            and self.max_attempts_per_case > MAX_ATTEMPTS_PER_CASE
        ):
            raise ValueError(
                f"max_attempts_per_case {self.max_attempts_per_case} exceeds the maximum of "
                f"{MAX_ATTEMPTS_PER_CASE}"
            )
        if self.line_slack is not None and self.line_slack > MAX_LINE_SLACK:
            raise ValueError(
                f"line_slack {self.line_slack} exceeds the maximum of {MAX_LINE_SLACK} lines"
            )
        if _SAFE_ID_RE.fullmatch(self.campaign_id) is None:
            raise ValueError("campaign_id must be one safe path component")
        if len(self.models) != 2 or len(set(self.models)) != 2:
            raise ValueError("campaign requires exactly two distinct model slugs")
        providers: list[str] = []
        for model in self.models:
            provider, separator, model_id = model.partition("/")
            if not separator or not provider or not model_id:
                raise ValueError("campaign models must be full provider/model slugs")
            providers.append(provider)
        if len(set(providers)) != 2:
            raise ValueError("campaign models must use two distinct providers")
        if set(self.model_pins) != set(self.models) or any(
            not pin.strip() for pin in self.model_pins.values()
        ):
            raise ValueError("model_pins must provide an immutable identity for each model")
        if any(self.model_pins[model] != model for model in self.models):
            raise ValueError(
                "each requested model slug must directly name its declared immutable pin"
            )
        if len(set(self.unversioned_models)) != len(self.unversioned_models) or not set(
            self.unversioned_models
        ) <= set(self.models):
            raise ValueError("unversioned_models must name distinct models of the campaign")
        case_ids = [case.case_id for case in self.cases]
        if not case_ids or len(case_ids) != len(set(case_ids)):
            raise ValueError("campaign cases must be non-empty with unique IDs")
        excluded = [case.case_id for case in self.cases if case.provenance.excluded_reason]
        if excluded:
            raise ValueError(
                "an excluded case must not appear in the campaign manifest: " + ", ".join(excluded)
            )
        if self.expected_case_count != len(self.cases):
            raise ValueError("expected_case_count must equal the frozen case count")
        for value in (
            self.detection_label_receipt_path,
            self.judge_calibration_receipt_path,
        ):
            if value is None:
                continue
            path = Path(value)
            if path.is_absolute() or ".." in path.parts:
                raise ValueError("receipt paths must be confined relative paths")
        if self.scoring == "judge" and (
            self.judge_calibration_receipt_path is None
            or self.judge_calibration_receipt_sha256 is None
        ):
            raise ValueError("judge scoring requires a judge calibration receipt")
        if self.scoring == "location" and self.judge_calibration_receipt_path is not None:
            raise ValueError("location scoring must not claim a judge calibration receipt")
        if self.reserved_spend_usd > self.total_campaign_spend_ceiling_usd:
            raise ValueError("conservative campaign reservation exceeds the spend ceiling")
        return self

    @property
    def scoring_line_slack(self) -> int:
        """The line slack every run of this campaign must score with."""
        return DEFAULT_LINE_SLACK if self.line_slack is None else self.line_slack

    @property
    def reserved_spend_usd(self) -> float:
        """Worst-case reservation for exactly two no-retry provider runs."""
        return len(self.models) * self.expected_case_count * self.per_review_cost_budget_usd


def case_draw_error(manifest: BenchmarkCampaignManifest) -> str | None:
    """Return why the manifest's cases are not exactly its recorded draws, else ``None``.

    Every case's ``selected_by`` must be ``sample:<seed>:<population-sha256>:<n>``
    naming one of ``manifest.samples``; the cases carrying a selector must be
    that sample's draw minus its listed exclusions, each with a reason. Each
    sample's seed is ``sample_seed(population, campaign_id)``. All
    cases of each class come from their own sample, every sample is drawn from at
    least ``MIN_SAMPLE_POPULATION`` candidates, and no draw takes more than
    ``MAX_SAMPLE_FRACTION`` of its population.
    """
    by_selector = {sample.selector: sample for sample in manifest.samples}
    drawn_cases: dict[str, list[str]] = {}
    class_selectors: dict[str, set[str]] = {"clean": set(), "defective": set()}
    for case in manifest.cases:
        selector = case.provenance.selected_by
        if SAMPLE_SELECTOR_RE.fullmatch(selector) is None:
            return f"campaign case selected_by is not a recorded draw: {case.case_id}"
        if selector not in by_selector:
            return f"campaign case names no recorded population: {case.case_id}"
        drawn_cases.setdefault(selector, []).append(case.provenance.pull_url)
        class_selectors[case.provenance.case_class].add(selector)
    if (
        len(manifest.samples) != 2
        or len(drawn_cases) != 2
        or any(len(selectors) != 1 for selectors in class_selectors.values())
    ):
        return (
            "campaign cases must come from one recorded sample per case class "
            f"(clean, defective): {len(manifest.samples)} samples recorded"
        )
    for selector, sample in by_selector.items():
        if sample.seed != sample_seed(sample.population, manifest.campaign_id):
            return (
                f"sample {selector} seed is not the one derived from its population and "
                "the campaign id"
            )
        if len(sample.population) < MIN_SAMPLE_POPULATION:
            return (
                f"sample {selector} must be drawn from a population of at least "
                f"{MIN_SAMPLE_POPULATION} candidates: it has {len(sample.population)}"
            )
        if sample.size > MAX_SAMPLE_FRACTION * len(sample.population):
            return (
                f"sample {selector} draws {sample.size} candidates, more than half of its "
                f"population of {len(sample.population)}"
            )
        drawn = sample.draw()
        if not set(sample.excluded) <= set(drawn):
            return f"sample {selector} excludes a candidate it did not draw"
        if any(not reason.strip() for reason in sample.excluded.values()):
            return f"sample {selector} excludes a candidate without a reason"
        cap = max_exclusions(sample.size)
        if len(sample.excluded) > cap:
            return (
                f"sample {selector} excludes {len(sample.excluded)} drawn candidates; "
                f"at most {cap} may be excluded from a draw of {sample.size}"
            )
        for reason in sample.excluded.values():
            if exclusion_reason_code(reason) is None:
                return (
                    f"sample {selector}: an exclusion reason must start with one of "
                    f"{', '.join(EXCLUSION_REASONS)} (then optionally ': ' and free text): "
                    f"{reason!r}"
                )
        listed = Counter(drawn_cases.get(selector, []))
        expected = Counter(url for url in drawn if url not in sample.excluded)
        if listed != expected:
            return f"campaign case list does not match the recorded draw: {selector}"
    return None


AttemptOutcome = Literal["completed", "failed", "discarded"]


class CampaignAttemptEvent(BaseModel):
    """One line of the campaign's append-only attempt log.

    A ``start`` line is written before a case's review begins; an ``end`` line
    records its outcome once. A later ``discard`` line records why the operator
    discarded a completed review before re-running it.
    """

    model_config = ConfigDict(extra="forbid")

    model: str
    repetition: int = Field(gt=0)
    case_id: str
    attempt: int = Field(gt=0)
    event: Literal["start", "end", "discard"]
    at: AwareDatetime
    outcome: AttemptOutcome | None = None
    reason: str | None = None

    @model_validator(mode="after")
    def _outcome_on_end(self) -> Self:
        if (self.event == "end") != (self.outcome is not None):
            raise ValueError("an attempt's end, and only its end, records an outcome")
        if self.event == "discard" and not (self.reason or "").strip():
            raise ValueError("discarding a completed attempt requires a reason")
        return self


class AttemptRecord(BaseModel):
    """One attempt as the log tells it: when it started and how it ended."""

    model_config = ConfigDict(extra="forbid")

    attempt: int
    started_at: datetime
    ended_at: datetime | None = None
    outcome: AttemptOutcome | None = None
    reason: str | None = None


AttemptKey = tuple[str, int, str]


def append_attempt_event(path: Path, event: CampaignAttemptEvent) -> None:
    """Append one event to the attempt log and flush it to disk before returning."""
    line = event.model_dump_json() + "\n"
    with path.open("a", encoding="utf-8") as handle:
        handle.write(line)
        handle.flush()
        os.fsync(handle.fileno())


def read_attempt_log(path: Path) -> list[CampaignAttemptEvent]:
    """Parse the attempt log, one JSON event per non-blank line.

    Raises:
        ValueError: A line is not a valid attempt event.
    """
    events: list[CampaignAttemptEvent] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            events.append(CampaignAttemptEvent.model_validate_json(line))
        except ValidationError as exc:
            fields = "; ".join(
                f"{'.'.join(str(part) for part in error['loc']) or 'line'}: {error['msg']}"
                for error in exc.errors()
            )
            raise ValueError(f"attempt log line {number} is invalid: {fields}") from exc
    return events


def attempt_history(events: list[CampaignAttemptEvent]) -> dict[AttemptKey, list[AttemptRecord]]:
    """Group the log into ``(model, repetition, case id)`` → attempts in number order.

    Raises:
        ValueError: The events or timestamps of an attempt are inconsistent,
            or the numbers of one case are not ``1..n``.
    """
    history: dict[AttemptKey, dict[int, AttemptRecord]] = {}
    for event in events:
        key = (event.model, event.repetition, event.case_id)
        attempts = history.setdefault(key, {})
        if event.event == "start":
            if event.attempt in attempts:
                raise ValueError(f"attempt {event.attempt} of {event.case_id} starts twice")
            attempts[event.attempt] = AttemptRecord(attempt=event.attempt, started_at=event.at)
            continue
        record = attempts.get(event.attempt)
        label = f"attempt {event.attempt} of {event.case_id}"
        if record is None:
            raise ValueError(f"{label}: {event.event} without a start")
        if event.event == "discard":
            if record.outcome != "completed" or record.ended_at is None:
                raise ValueError(f"{label} must have completed before it can be discarded")
            if event.at < record.ended_at:
                raise ValueError(f"{label} discarded before its end")
            record.outcome = "discarded"
        else:
            if record.ended_at is not None:
                raise ValueError(f"{label} ends twice")
            if event.at < record.started_at:
                raise ValueError(f"{label} ends before its start")
            record.ended_at = event.at
            record.outcome = event.outcome
        record.reason = event.reason
    ordered: dict[AttemptKey, list[AttemptRecord]] = {}
    for key, attempts in history.items():
        numbers = sorted(attempts)
        if numbers != list(range(1, len(numbers) + 1)):
            raise ValueError(f"attempts of {key[2]} are not numbered from 1 without gaps")
        ordered[key] = [attempts[number] for number in numbers]
    return ordered


def discarded_attempts(
    history: dict[AttemptKey, list[AttemptRecord]], models: list[str]
) -> dict[str, int]:
    """Count, per model, the logged attempts that are not a case's last (kept) attempt."""
    counts = dict.fromkeys(models, 0)
    for (model, _, _), attempts in history.items():
        counts[model] = counts.get(model, 0) + len(attempts) - 1
    return counts
