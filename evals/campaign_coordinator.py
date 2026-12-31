"""Private, approval-driven campaign continuation. The default path is fully offline."""

from __future__ import annotations

import argparse
import asyncio
import fcntl
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import contextmanager
from decimal import Decimal
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, PositiveFloat, PositiveInt

from evals import adjudication_pair, campaign_builder
from evals import repeated_detection as runner
from evals.campaign_dry_run import run_dry_run
from mergecraft.evals.campaign import attempt_history, read_attempt_log
from mergecraft.evals.labelling import LabelSet
from mergecraft.evals.live_run import ReviewBudget, _bounded_environment
from mergecraft.evals.release import RELEASE_BAR_CASES_PER_CLASS
from mergecraft.evidence.packet import MergeEvidencePacket
from mergecraft.run_outcome import RunOutcome
from mergecraft.utils.atomic_write import write_text_atomically

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

REPO = Path(__file__).resolve().parents[1]
SLACK = 3
Record = dict[str, Any]


def _read(path: Path) -> Record:
    data = json.loads(path.read_bytes())
    if not isinstance(data, dict):
        raise ValueError("expected an object")
    return data


def _save(path: Path, obj: Record) -> None:
    write_text_atomically(path, json.dumps(obj, sort_keys=True, allow_nan=False) + "\n")


def _digest(*values: object) -> str:
    return hashlib.sha256(json.dumps(values, sort_keys=True, allow_nan=False).encode()).hexdigest()


def _sha(path: Path) -> str:
    if path.is_symlink() or not path.is_file():
        raise ValueError("expected a regular file")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _tree(folder: Path) -> str:
    hashes = {}
    for path in folder.rglob("*"):
        if path.is_symlink():
            raise ValueError("symlink in evidence")
        if not path.is_dir():
            hashes[path.relative_to(folder).as_posix()] = _sha(path)
    return _digest(hashes)


@contextmanager
def _lock(root: Path) -> Iterator[None]:
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(root, os.O_DIRECTORY | os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


class Pause(Exception):
    """Waiting for a documented decision, not an execution error."""


class Journal:
    """Atomic intent and receipt ledger scoped to one private run and revision."""

    def __init__(self, root: Path, revision: str) -> None:
        self.root = root
        self.path = root / "journal.json"
        marker = root / ".run"
        if not self.path.exists():
            if any(
                (root / name).exists()
                for name in ("inputs", "results", "hitl", "rehearsal", "approvals")
            ):
                raise ValueError("missing journal for existing evidence")
            with marker.open("x", encoding="utf-8") as stream:
                stream.write(uuid.uuid4().hex)
            _save(
                self.path,
                {
                    "run": marker.read_text(),
                    "revision": revision,
                    "entries": {},
                    "approvals": {},
                    "status": {},
                },
            )
        self.data = _read(self.path)
        if self.data["revision"] != revision or self.data["run"] != marker.read_text():
            raise ValueError("revision or run changed")
        self.entries: Record = self.data["entries"]
        for gate, digest in self.data["approvals"].items():
            self._verify(gate, digest)

    def save(self) -> None:
        _save(self.path, self.data)

    def show(self, gate: str, action: str, **counts: Any) -> None:
        self.data["status"] = {"gate": gate, "action": action, **counts}
        self.save()

    def pause(self, gate: str, action: str, **counts: Any) -> None:
        self.show(gate, action, **counts)
        raise Pause

    def _verify(self, gate: str, digest: str) -> None:
        path = self.root / "approvals" / f"{gate}.json"
        if path.is_symlink() or not path.is_file():
            raise ValueError("missing authorization")
        approval = _read(path)
        if approval.get("approved") is not True or approval != {
            "gate": gate,
            "digest": digest,
            "approved": True,
        }:
            raise ValueError("invalid or stale authorization")

    def approve(self, gate: str, scope: object, **counts: Any) -> None:
        digest = _digest(self.data["run"], self.data["revision"], gate, scope)
        accepted = self.data["approvals"]
        if gate not in accepted:
            if not (self.root / "approvals" / f"{gate}.json").exists():
                self.pause(gate, "review scope and record approval", digest=digest, **counts)
            self._verify(gate, digest)
            accepted[gate] = digest
            self.save()
        if accepted[gate] != digest:
            raise ValueError("approved scope changed")
        self._verify(gate, digest)

    def once(
        self,
        stage: str,
        scope: object,
        perform: Callable[[], Any],
        *,
        reconcile: Callable[[], Any] | None = None,
    ) -> Any:
        """Persist intent before an effect. Only retry via explicit reconciliation."""
        digest = _digest(self.data["run"], self.data["revision"], stage, scope)
        if stage in self.entries:
            entry = self.entries[stage]
            if entry["digest"] != digest:
                raise ValueError("changed stage input")
            if "receipt" in entry:
                return entry["receipt"]
            if reconcile is None:
                raise ValueError("uncertain prior execution")
            perform = reconcile
        else:
            entry = self.entries[stage] = {"digest": digest}
            self.show(stage, "verify outstanding effect before retry")
        entry["receipt"] = perform()
        self.save()
        return entry["receipt"]


class Config(BaseModel):
    """Operator-provided G1 settings. Provider credentials never enter this record."""

    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    mode: Literal["hitl", "file"] = "hitl"
    models: list[str]
    unversioned_models: list[str] = Field(default_factory=list)
    operator_custody: bool = False
    reviewers: dict[str, PositiveInt]
    endpoint: str = ""
    workflow_digest: str = ""
    timeout_seconds: PositiveInt = 1800
    token_limit: PositiveInt = 2_000_000


class Limits(BaseModel):
    """The operator attests that corresponding provider-side controls are active."""

    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    per_review: PositiveFloat
    ceiling: PositiveFloat
    external_limits: bool


def _labels(inputs: Path) -> tuple[Path, Path]:
    return inputs / "labels/reviewer-a.json", inputs / "labels/reviewer-b.json"


def _file_mode(book: Journal, config: Config) -> None:
    from evals.campaign_preflight import verify_draw

    root = book.root
    folder = root / "submissions"
    inputs = root / "inputs"
    a, b = _labels(folder)
    if not a.exists() or not b.exists():
        book.pause(
            "collecting", "await both independent files", locked=int(a.exists()) + int(b.exists())
        )
    labels = [LabelSet.model_validate_json(path.read_bytes()) for path in (a, b)]
    original = folder / "original"
    source_draw = original if original.exists() else inputs
    expected = {row["case_id"] for row in _read(source_draw / "cases.json")["cases"]}
    if {s.rater for s in labels} != set(config.reviewers) or any(
        s.synthetic or set(s.cases) != expected for s in labels
    ):
        raise ValueError("unapproved or incomplete submissions")
    template = folder / "template.json"

    def compare() -> str:
        resolution, agreement = adjudication_pair.compare_labels(a, b, slack=SLACK)
        _save(folder / "agreement.json", agreement)
        _save(template, resolution)
        return _sha(template)

    if book.once("compare", [_sha(a), _sha(b)], compare, reconcile=compare) != _sha(template):
        raise ValueError("comparison drift")
    resolution = folder / "resolution.json"
    if not resolution.exists():
        book.pause("resolving", "settle the comparison and supply resolution", locked=2)
    exclusions = folder / "exclusions.json"
    omitted = _read(exclusions) if exclusions.exists() else {}
    if not omitted.keys() <= {k for k, v in _read(template)["cases"].items() if v["final"] is None}:
        raise ValueError("only unresolved cases may be excluded")
    with tempfile.TemporaryDirectory(dir=folder) as temp:
        stage = shutil.copytree(source_draw, Path(temp) / "inputs")
        (stage / "labels").mkdir()
        for source, target in zip(
            (a, b, resolution), (*_labels(stage), stage / "resolution.json"), strict=True
        ):
            shutil.copyfile(source, target)
        for case_id, reason in omitted.items():
            campaign_builder.exclude_case(stage, case_id, reason)
        # An approval or a sealed settlement cannot be corrected, so refuse bad input first.
        _rehearse_freeze(stage, config, Path(temp) / "check")
        if omitted:
            book.approve("G2-exclusions", [_sha(template), omitted])
        if original.exists():
            if _settlement(stage) != _settlement(inputs):
                raise ValueError("file settlement changed")
        else:
            inputs.rename(original)
            stage.rename(inputs)
    verify_draw(root)


def _settle(book: Journal, config: Config, sheet: str, client: Any) -> str:
    inputs = book.root / "inputs"
    if config.mode == "file":
        _file_mode(book, config)
    else:
        response = client.advance(book.root, sheet_sha256=sheet, slack=SLACK, poll_seconds=5)
        if response["state"] == "exclusions":
            digest = response["exclusions_sha256"]
            book.approve("G2-exclusions", [sheet, digest])
            response = client.advance(
                book.root, sheet_sha256=sheet, slack=SLACK, approved_exclusions_sha256=digest
            )
        if response["state"] != "complete":
            book.pause(
                response["state"],
                "await human reviews and advance again",
                counts=sorted(response["counts"].values()),
                alert=response.get("alert"),
                locked=len(response["locked"]),
                unresolved=response["unresolved"],
            )
    return _settlement(inputs)


def _freeze(inputs: Path, config: Config, limits: Limits) -> dict[str, int]:
    manifest = inputs / "manifest.json"
    receipt = inputs / "receipts/labels.json"
    counts = campaign_builder.write_manifest(
        inputs,
        models=config.models,
        review_budget_usd=limits.per_review,
        ceiling_usd=limits.ceiling,
        timeout_seconds=config.timeout_seconds,
        token_limit=config.token_limit,
        unversioned_models=config.unversioned_models,
        operator_custody=config.operator_custody,
    )
    a, b = _labels(inputs)
    receipt.parent.mkdir(exist_ok=True)
    adjudication_pair.freeze_receipt(
        manifest_path=manifest,
        cases_path=inputs / "cases.json",
        labels_a=a,
        labels_b=b,
        resolution_path=inputs / "resolution.json",
        output_path=receipt,
        slack=SLACK,
    )
    adjudication_pair.pin_receipt(manifest, inputs / "protocol.json", receipt)
    return counts


def _rehearse_freeze(inputs: Path, config: Config, scratch: Path) -> dict[str, int]:
    """Exercise the production receipt validators on a private copy of ``inputs``."""
    shutil.copytree(inputs, scratch)
    slots = 6 * len(_read(scratch / "resolution.json")["cases"])
    return _freeze(scratch, config, Limits(per_review=1, ceiling=slots, external_limits=True))


def _pilot_review(case: Path, output: Path, model: str, config: Config, cap: float) -> Record:
    from mergecraft.offline_review import run_offline_diff_review

    output.mkdir()
    evidence = output / "evidence.json"
    traces = output / "traces"
    patch = case / "task.patch"
    budget = ReviewBudget(
        per_review_timeout_seconds=config.timeout_seconds,
        per_review_token_limit=config.token_limit,
        per_review_cost_budget_usd=cap,
    )
    started = time.monotonic()
    with tempfile.TemporaryDirectory() as work, _bounded_environment(budget):
        repo = shutil.copytree(case / "repo", Path(work) / "repo")
        result = asyncio.run(
            asyncio.wait_for(
                run_offline_diff_review(
                    cwd=repo,
                    diff_file=patch,
                    model=model,
                    json_path=output / "findings.json",
                    evidence_packet_path=evidence,
                    trust_override="untrusted",
                    shell="disabled",
                    tracing_cli=[
                        "--tracing",
                        "--tracing-to",
                        "local_files",
                        "--trace-dir",
                        str(traces),
                        "--tracing-content",
                        "off",
                        "--no-tracing-export-untrusted-content",
                    ],
                ),
                timeout=config.timeout_seconds,
            )
        )
        if (
            not result.success
            or result.outcome is not RunOutcome.passed
            or result.diff_path is None
            or Path(result.diff_path).read_text().rstrip("\n") != patch.read_text().rstrip("\n")
        ):
            raise ValueError("pilot did not complete as approved")
    runner._verify_single_attempt(traces, model)
    packet = MergeEvidencePacket.model_validate_json(evidence.read_bytes())
    metrics = packet.run_metrics
    return {
        "model": packet.agent.executed_model,
        "requested": packet.agent.requested_model,
        "fallback": packet.agent.fallback_occurred,
        "attempts": 1,
        "seconds": time.monotonic() - started,
        "cost": metrics.recorded_cost_usd
        if metrics and metrics.cost_availability == "available"
        else None,
        "digest": _tree(output),
    }


def _limits(path: Path, slots: int) -> Limits:
    limits = Limits.model_validate_json(path.read_bytes())
    if not limits.external_limits or Decimal(str(limits.per_review)) * slots > Decimal(
        str(limits.ceiling)
    ):
        raise ValueError("provider controls or reservation insufficient")
    return limits


def _pilot(book: Journal, config: Config, settled: str) -> float:
    from evals.campaign_preflight import validate_patch

    root = book.root
    pilot = root / "pilot"
    if not (pilot / "limits.json").exists():
        book.pause("pilot_setup", "provide two isolated cases and pilot limits")
    limits = _limits(pilot / "limits.json", 4)
    seen = {row["provenance"]["pull_url"] for row in _read(root / "inputs/cases.json")["cases"]}
    cases = [pilot / "a", pilot / "b"]
    for case in cases:
        url = _read(case / "source.json")["pull_url"]
        if (
            not re.fullmatch(
                r"https://github.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/pull/[1-9][0-9]*", url
            )
            or url.casefold() in {s.casefold() for s in seen}
            or not (case / "repo").is_dir()
        ):
            raise ValueError("duplicate or invalid pilot")
        seen.add(url)
        validate_patch((case / "task.patch").read_bytes())
    scope = [settled, config.model_dump(), limits.model_dump(), *map(_tree, cases)]
    book.approve("G3-pilot", scope, reserved=4 * limits.per_review)
    costs = []
    for number, (case, model) in enumerate(
        (case, model) for case in cases for model in config.models
    ):
        output = pilot / f"run-{number}"
        result = book.once(
            f"pilot-{number}",
            scope,
            partial(_pilot_review, case, output, model, config, limits.per_review),
        )
        cost = result["cost"]
        if (
            result["model"] != model
            or result["requested"] != model
            or result["fallback"] is not False
            or result["attempts"] != 1
            or cost is None
            or not 0 <= cost <= limits.per_review
            or result["digest"] != _tree(output)
        ):
            raise ValueError("unverified pilot or billing")
        costs.append(float(cost))
        book.data["pilot"] = {
            "completed": len(costs),
            "reported": math.fsum(costs),
            "reserved": (4 - len(costs)) * limits.per_review,
        }
        book.save()
    return 2 * max(costs)


class Matrix:
    """Reserve before dispatch and reconcile only durable runner outcomes."""

    def __init__(self, book: Journal, limits: Limits, slots: int) -> None:
        self.book = book
        self.limits = limits
        self.results = book.root / "results"
        self.runs = self.results / "runs"
        self.log = self.results / runner.ATTEMPT_LOG_FILENAME
        self.seals = self.results / runner.SEALS_FILENAME
        self.slots = slots
        self.ledger: Record = book.data.setdefault(
            "matrix", {"attempts": [], "receipts": {}, "reported": 0, "completed": 0}
        )
        self.attempts: list[str] = self.ledger["attempts"]

    def reconcile(self) -> None:
        if self.attempts and _sha(self.seals) != self.ledger["seals"]:
            raise ValueError("label seals changed")
        events = read_attempt_log(self.log) if self.log.exists() else []
        history = attempt_history(events)
        if len(events) % 2 or len(events) // 2 != len(self.attempts):
            raise ValueError("unexplained or incomplete attempt")
        for index, event in enumerate(events[::2]):
            end = events[2 * index + 1]
            if (
                event.event != "start"
                or end.event != "end"
                or _digest(event.model, event.repetition, event.case_id, event.attempt)
                != self.attempts[index]
            ):
                raise ValueError("attempt log drift")
            if end.outcome not in ("failed", "completed") or (
                end.reason
                and any(
                    word in end.reason
                    for word in (
                        "billing",
                        "model",
                        "pinned",
                        "drift",
                        "ceiling",
                        "evidence does not match",
                    )
                )
            ):
                raise ValueError("unverified dispatch")
        receipts: Record = {}
        costs = []
        kept = {}
        for model, rep, _case in history:
            path = runner._result_path(self.runs, rep, model.partition("/")[0])
            if path.name in receipts:
                continue
            runner._finish_save(path)
            receipt_path = path.with_suffix(".receipt.json")
            receipt = runner._RunReceipt.model_validate_json(receipt_path.read_bytes())
            if (
                receipt.result_sha256 != _sha(path)
                or receipt.model != model
                or receipt.repetition != rep
            ):
                raise ValueError("result drift")
            receipts[path.name] = _sha(receipt_path)
            costs.extend([*receipt.recorded_costs.values(), *receipt.superseded_costs])
            kept.update(
                {(model, rep, case): attempt for case, attempt in receipt.case_attempts.items()}
            )
        expected = {
            key: records[-1].attempt
            for key, records in history.items()
            if records[-1].outcome == "completed"
        }
        if (
            kept != expected
            or len(costs) != len(self.attempts)
            or any(cost > self.limits.per_review for cost in costs)
        ):
            raise ValueError("unknown cost or missing kept result")
        if self.ledger.get("pending"):
            prior = self.log.read_bytes().splitlines(keepends=True)[:-2]
            if prior and hashlib.sha256(b"".join(prior)).hexdigest() != self.ledger["log"]:
                raise ValueError("prior log changed")
            last = events[-1]
            changed = runner._result_path(
                self.runs, last.repetition, last.model.partition("/")[0]
            ).name
            if any(
                receipts.get(name) != digest
                for name, digest in self.ledger["receipts"].items()
                if name != changed
            ):
                raise ValueError("prior receipt changed")
            self.ledger.update(pending=False, log=_sha(self.log), receipts=receipts)
        elif receipts != self.ledger["receipts"] or (
            events and _sha(self.log) != self.ledger["log"]
        ):
            raise ValueError("sealed receipts changed")
        self.ledger.update(
            completed=len(kept),
            reported=math.fsum(costs),
            measured=len(costs),
            reserved=0,
            retries=len(self.attempts) - len(history),
            failed=len(history) - len(kept),
        )
        self.book.save()
        if any(
            records[-1].attempt >= 3 and records[-1].outcome == "failed"
            for records in history.values()
        ):
            raise ValueError("max_attempts_per_case exhausted")

    def reserve(self, model: str, rep: int, case: str, attempt: int) -> None:
        self.reconcile()
        if attempt > 3 or attempt < 1:
            raise ValueError("retry exhaustion")
        if attempt == 3 and self.ledger.get("diagnosed", 0) < 2:
            raise ValueError("third attempt requires diagnosis")
        if Decimal(str(self.ledger["reported"])) + Decimal(str(self.limits.per_review)) > Decimal(
            str(self.limits.ceiling)
        ):
            raise ValueError("insufficient remaining budget")
        self.ledger.setdefault("seals", _sha(self.seals))
        self.attempts.append(_digest(model, rep, case, attempt))
        self.ledger.update(pending=True, reserved=self.limits.per_review)
        self.book.show("matrix", "reconcile provider and runner receipts before retry")

    def run(self) -> None:
        self.reconcile()
        if self.ledger["completed"] == self.slots:
            runner._load_campaign(
                self.book.root / "inputs/protocol.json", seals=runner._recorded_seals(self.runs)
            )
            return
        if (
            self.ledger["completed"] < self.slots
            and self.ledger["failed"]
            and self.ledger.get("diagnosed") != len(self.attempts)
        ):
            self.book.approve(f"G3-recover-{len(self.attempts)}", self.ledger["log"])
            self.ledger["diagnosed"] = len(self.attempts)
            self.book.save()
        try:
            runner.run_campaign(
                self.book.root / "inputs/protocol.json",
                self.runs,
                resume=self.runs.exists(),
                before_dispatch=self.reserve,
            )
        except ValueError:
            self.reconcile()
            if (
                self.ledger["failed"]
                and self.ledger.get("diagnosed") != len(self.attempts)
                and self.ledger["completed"] < self.slots
            ):
                self.book.approve(f"G3-recover-{len(self.attempts)}", self.ledger["log"])
            raise
        self.reconcile()
        if self.ledger["completed"] != self.slots:
            raise ValueError("matrix incomplete")


def _settlement(inputs: Path) -> str:
    return _digest(
        *(
            _sha(p)
            for p in (
                *_labels(inputs),
                inputs / "resolution.json",
                inputs / "cases.json",
                inputs / "selection.json",
            )
        )
    )


def _qualify(book: Journal, config: Config) -> int:
    inputs = book.root / "inputs"
    rows = _read(inputs / "resolution.json")["cases"]
    counts = [
        sum(row["final"]["class"] == kind for row in rows.values())
        for kind in ("clean", "defective")
    ]
    if min(counts) < RELEASE_BAR_CASES_PER_CLASS:
        book.pause("below_release_bar", "stop before spending and preserve the cohort")
    # Repeat the validation on the committed inputs before any paid review.
    with tempfile.TemporaryDirectory(dir=book.root) as tmp:
        staged = Path(tmp) / "inputs"
        checked = _rehearse_freeze(inputs, config, staged)
        if min(checked.values()) < RELEASE_BAR_CASES_PER_CLASS:
            book.pause("below_release_bar", "preserve the cohort")
        runner._load_campaign(staged / "protocol.json")
    return 6 * len(rows)


def _freeze_live(book: Journal, config: Config, limits: Limits) -> str:
    inputs = book.root / "inputs"
    # Commit the validated directory via same-filesystem renames. Retain the original.
    saved = book.root / "before-freeze"
    staged = book.root / "staged-inputs"
    if not saved.exists():
        with tempfile.TemporaryDirectory(dir=book.root) as tmp:
            work = shutil.copytree(inputs, Path(tmp) / "inputs")
            _freeze(work, config, limits)
            runner._load_campaign(work / "protocol.json")
            if not staged.exists():
                work.rename(staged)
        inputs.rename(saved)
    if not inputs.exists():
        staged.rename(inputs)
    campaign = runner._load_campaign(inputs / "protocol.json")
    if (
        campaign.manifest.models != config.models
        or campaign.manifest.unversioned_models != config.unversioned_models
        or campaign.manifest.operator_custody != config.operator_custody
        or campaign.manifest.per_review_cost_budget_usd != limits.per_review
        or campaign.manifest.total_campaign_spend_ceiling_usd != limits.ceiling
        or campaign.protocol.synthetic
    ):
        raise ValueError("unapproved protocol")
    return _tree(inputs)


def _live(book: Journal) -> None:
    from evals import campaign_preflight as preflight
    from evals import campaign_publish
    from evals.campaign_hitl import CampaignHitl, HitlConfig

    root = book.root
    inputs = root / "inputs"
    config = Config.model_validate_json((root / "campaign.json").read_bytes())
    if (
        len(config.models) != 2
        or len({model.partition("/")[0].casefold() for model in config.models}) != 2
        or any(not model.partition("/")[2] for model in config.models)
        or len(config.reviewers) != 2
        or len(set(config.reviewers.values())) != 2
    ):
        raise ValueError("need two providers and two reviewers")
    if not set(config.unversioned_models) <= set(config.models):
        raise ValueError("unversioned_models must name models of the campaign")
    client = None
    if config.mode == "hitl":
        client = CampaignHitl(
            HitlConfig(config.endpoint, book.data["run"], config.reviewers, config.workflow_digest)
        )
    proposal_path = root / "preflight/proposal.json"
    proposal = _read(proposal_path) if proposal_path.exists() else preflight.probe(root)
    if not proposal["ready"]:
        book.pause(
            "shortages",
            "inspect preflight and refresh incomplete probes",
            shortages=len(proposal["shortages"]),
        )
    rules = proposal["rules"]
    if (rules["clean_cases"], rules["defective_cases"]) != (36, 48):
        raise ValueError("unexpected draw size")
    approved = proposal["digest"]
    book.approve("G1", [approved, config.model_dump(), SLACK])
    if client is not None and "receipt" not in book.entries.get("draw", {}):
        client.check()

    def draw() -> str:
        return preflight.draw(root, approved)

    sheet = book.once("draw", approved, draw, reconcile=draw)
    if (
        not inputs.exists()
        and "freeze" in book.entries
        and "receipt" not in book.entries["freeze"]
        and (root / "before-freeze").exists()
    ):
        (root / "staged-inputs").rename(inputs)
    original = root / ("hitl" if client is not None else "submissions") / "original"
    if (
        not inputs.exists()
        and "labels" in book.entries
        and "receipt" not in book.entries["labels"]
        and original.is_dir()
    ):
        original.rename(inputs)
    if preflight.verify_draw(root) != sheet:
        raise ValueError("sheet changed")

    def collect() -> str:
        return _settle(book, config, sheet, client)

    settled = book.once("labels", sheet, collect, reconcile=collect)
    if settled != _settlement(inputs) or preflight.verify_draw(root) != sheet:
        raise ValueError("settlement drift")
    book.approve("G2", [sheet, settled])
    slots = book.once(
        "validate",
        settled,
        lambda: _qualify(book, config),
        reconcile=lambda: _qualify(book, config),
    )
    proposed = _pilot(book, config, settled)
    if not (root / "full.json").exists():
        book.pause(
            "full_setup",
            "configure limits and quota",
            slots=slots,
            proposed=proposed,
            minimum=slots * proposed,
        )
    limits = _limits(root / "full.json", slots)
    scope = [settled, book.data["approvals"]["G3-pilot"], proposed, limits.model_dump(), slots]
    book.approve("G3-full", scope, reserved=slots * limits.per_review, slots=slots)

    def freeze() -> str:
        return _freeze_live(book, config, limits)

    frozen = book.once("freeze", scope, freeze, reconcile=freeze)

    def check() -> None:
        if (
            preflight.verify_draw(root) != sheet
            or _tree(inputs) != frozen
            or _settlement(inputs) != settled
        ):
            raise ValueError("frozen inputs changed")

    check()
    matrix = Matrix(book, limits, slots)
    matrix.run()
    check()

    def prepare() -> str:
        return campaign_publish.prepare(root)

    pair = book.once("prepare", frozen, prepare, reconcile=prepare)
    book.approve("G4", [frozen, pair])
    check()

    def publish() -> str:
        return campaign_publish.publish(root, pair)

    url = book.once("publish", pair, publish, reconcile=publish)
    gate = campaign_publish.monitor(root, pair, url)
    book.show(
        gate,
        "review handoff"
        if gate == "complete"
        else "inspect evidence PR and advance after CI, merge or promotion",
    )


def status(root: Path) -> Record:
    """Read the content-free status without taking the writer lock."""
    state = _read(root / "journal.json")
    matrix = state.get("matrix", {})
    return {
        **state["status"],
        "pilot": state.get("pilot", {}),
        "matrix": {
            k: matrix[k]
            for k in ("completed", "measured", "reported", "reserved", "retries", "failed")
            if k in matrix
        },
    }


def _git(*args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=REPO, text=True).strip()


def advance(root: Path, *, live: bool = False) -> Record:
    """Rehearse offline or continue a single approved live campaign."""
    root = root.resolve()
    if root.is_relative_to(REPO) or REPO.is_relative_to(root):
        raise ValueError("choose a separate private directory")
    with _lock(root):
        if root.stat().st_mode & 0o077:
            raise ValueError("root must be private")
        if any(
            (root / name).is_symlink()
            for name in (
                ".run",
                "journal.json",
                "campaign.json",
                "approvals",
                "full.json",
                "pilot",
                "preflight",
                "inputs",
                "results",
                "hitl",
                "submissions",
                "rehearsal",
                "staged-inputs",
                "before-freeze",
            )
        ):
            raise ValueError("unsafe campaign paths")
        if live and _git("status", "--porcelain"):
            raise ValueError("dirty checkout")
        book = Journal(root, _git("rev-parse", "HEAD"))

        def rehearse() -> bool:
            run_dry_run(root / "rehearsal")
            return True

        book.once("rehearsal", _sha(REPO / "uv.lock"), rehearse)
        if live:
            try:
                _live(book)
            except Pause:
                pass
            except Exception:
                book.show(
                    "blocked", "inspect private inputs and outstanding receipts before recovery"
                )
                raise
        elif (
            len(book.entries) == 1
            and not book.data["approvals"]
            and book.data["status"]["gate"] == "rehearsal"
        ):
            book.show("simulation_complete", "supply live configuration only for an authorized run")
    return status(root)


def _main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["advance", "status"])
    parser.add_argument("root", type=Path)
    parser.add_argument("--live", action="store_true")
    args = parser.parse_args()
    try:
        report = (
            status(args.root) if args.command == "status" else advance(args.root, live=args.live)
        )
    except Exception:
        sys.stderr.write(
            "Campaign blocked. Inspect the private journal, approvals, locks and evidence.\n"
        )
        return 1
    sys.stdout.write(json.dumps(report, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
